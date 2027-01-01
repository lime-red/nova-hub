"""The SR games, Barren Realms Elite and Falcon's Eye, as the hub carries them.

DOS doors run under dosemu. The hub's copy of the game sees every packet a
member uploads, routed through it or not; packets the game writes come out of
its OUTBOUND under 8.3 names whose 000-999 sequence wraps, so a name is reused
and a reused name is a new packet. The game itself sends the nodelist, as
BRNODES.<league> or FENODES.<league>, once the hub has put it in the game's
nodes file.
"""

import hashlib
import os
import shutil
import time
from pathlib import Path
from typing import Optional

from backend.core.clock import utcnow
from backend.models.database import League, Packet, ProcessingRunFile
from backend.services.attack_trace import record_safely
from backend.services.games import game_for_letter, nodelist_game
from backend.services.league_games import league_game
from backend.services.league_utils import QUARANTINED_HANDS_CHANGED, board_clients
from backend.services.packet_service import parse_packet_filename
from backend.services.providers.base import (
    GameProvider, hub_hex, logger, publish_nodelist, quarantine,
)

# Written by the scores command into scores_folder; ingested after each run.
SCORE_FILES = (
    "BBSLAND.ANS",
    "BBSSCORE.ANS",
    "BBSWLAND.ANS",
    "BBSWORTH.ANS",
    "PLYLAND.ANS",
    "PLYSCORE.ANS",
    "PLYWLAND.ANS",
    "PLYWORTH.ANS",
    "SCORES.ANS",
    "YESNEWS.ANS",
    "tdynews.ans",
)


def _find(directory: Path, filename: str) -> Optional[Path]:
    from backend.services.processing_service import find_file_case_insensitive
    return find_file_case_insensitive(directory, filename)


class SRGamesProvider(GameProvider):
    checks_sequences = True
    reuses_names = True
    expire_packet_files = False
    reads_transcripts = True

    # -- where the game is ----------------------------------------------------

    def outbound_dir(self, service, league: League) -> Optional[Path]:
        install = league_game(service.config, league)
        return install.outbound if install else None

    # -- one league's batch ---------------------------------------------------

    async def process_league(self, service, league: League, packets: list, run_id: int) -> dict:
        game_type = game_for_letter(league.game_type).code
        league_id = league.league_id  # the string league number, like "555"
        data_dir = service.config.get("server", {}).get("data_dir", "./data")

        # Hub packet directories (where packets arrive/depart for the hub)
        hub_inbound_dir = Path(data_dir) / "packets" / "inbound"
        hub_outbound_dir = Path(data_dir) / "packets" / "outbound"
        hub_processed_dir = Path(data_dir) / "packets" / "processed"

        # Game processing directories (where BRE/FE looks for packets)
        install = league_game(service.config, league)
        if install is None:
            return {"status": "error", "error": f"League {league.full_id} has no game at the hub"}
        game_inbound_dir, game_outbound_dir = install.inbound, install.outbound
        game_inbound_dir.mkdir(parents=True, exist_ok=True)
        game_outbound_dir.mkdir(parents=True, exist_ok=True)

        # #406: each upload this batch hands the game is first moved out of hub
        # inbound into a folder of this run's own, and archived from there. An
        # upload arriving under the same name while the game runs lands in a
        # fresh inbound file, for the next batch, instead of being archived as
        # though this one had processed it. What isn't archived goes back.
        claim_dir = Path(data_dir) / "packets" / "claimed" / str(run_id)
        claimed: dict = {}
        claimed_sums: dict = {}      # name -> sha256 of the claimed file
        replaced: set = set()        # names whose file is a later upload's
        # Only the bytes of a row in this batch are this batch's: an upload
        # that took the name after the batch was read is the next one's, and
        # goes back (#416 F5).
        wanted: dict = {}
        for p in packets:
            wanted.setdefault(p.filename.upper(), set()).add(p.checksum)

        def claim(filename: str) -> Optional[Path]:
            name = filename.upper()
            held = claimed.get(name)
            if held is not None and held.exists():
                return held
            src = _find(hub_inbound_dir, filename)
            if src is None:
                return None
            claim_dir.mkdir(parents=True, exist_ok=True)
            dst = claim_dir / src.name
            os.replace(src, dst)
            try:
                digest = hashlib.sha256(dst.read_bytes()).hexdigest()
            except OSError:
                digest = None
            if digest is None or digest not in wanted.get(name, ()):
                replaced.add(name)
                self._unclaim({name: dst}, claim_dir, hub_inbound_dir, hub_processed_dir)
                return None
            claimed[name] = dst
            claimed_sums[name] = digest
            return dst

        try:
            # Step 1: Copy packets from hub inbound to game inbound (case-insensitive)
            # Remember what we handed the game, so step 6 can tell whether it took it.
            delivered = []
            # #402: each path in the game's inbound -> (the row its bytes are,
            # the bytes). Two uploads under one name leave one file, so it goes
            # with the row whose checksum it matches, the newest if several.
            handed = {}
            for packet in packets:
                src = claim(packet.filename)

                if src:
                    dst = game_inbound_dir / packet.filename
                    shutil.copy2(src, dst)
                    delivered.append(dst)
                    try:
                        data = dst.read_bytes()
                    except OSError:
                        data = None
                    if data is not None and (not packet.checksum
                                             or hashlib.sha256(data).hexdigest() == packet.checksum):
                        previous = handed.get(dst)
                        if previous is None or (packet.id or 0) > (previous[0].id or 0):
                            handed[dst] = (packet, data)
                    logger.debug(f"Copied: {src.name} -> {dst}")
                else:
                    logger.warning(f"Source file not found in hub inbound: {packet.filename}")

            # Step 2: Run dosemu
            logger.info(f"Running {game_type} for league {league_id} via Dosemu...")
            dosemu_result = await service.dosemu_runner.run_game_process(install)

            if dosemu_result["status"] != "success":
                logger.error(
                    f"Dosemu error: {dosemu_result.get('error', 'Unknown')}"
                )
                return dosemu_result

            # What the game read and threw away as a duplicate (#402), marked
            # before step 3 commits processed_at, so the two are saved together
            # and nothing after can lose the mark. A file still in the game's
            # inbound was never read: step 6 reports it.
            self._find_ignored(league, run_id, dosemu_result.get("output") or "",
                               [(p, data) for path, (p, data) in handed.items()
                                if not path.exists()])

            # Step 3: Mark packets as processed and archive (case-insensitive)
            hub_processed_dir.mkdir(parents=True, exist_ok=True)
            hub_outbound_dir.mkdir(parents=True, exist_ok=True)

            # As packet rows store a board: "10" in config is 0A here (#378).
            hub_index = hub_hex(service.config)

            archived: set = set()
            for packet in packets:
                packet.processed_at = utcnow()
                packet.is_processed = True
                name = packet.filename.upper()

                # Archive - move this batch's claimed copy to hub processed.
                # Only for the row those bytes are: a row whose file a later
                # upload replaced, or that was lost, is routed nowhere and
                # says so (#416 F5).
                if claimed_sums.get(name) != packet.checksum:
                    packet.has_error = True
                    packet.error_message = (
                        "a later upload under its name replaced its file before the "
                        "hub's game read it" if name in claimed_sums or name in replaced else
                        "its file was not in hub inbound when the hub's game ran")
                    logger.warning(f"{packet.filename} (row {packet.id}): {packet.error_message}")
                    continue
                if name in archived:
                    continue      # the same bytes, already routed
                src = claimed.get(name)
                if src is None or not src.exists():
                    # Claimed and matched, then gone: never a delivery (#416 F10).
                    packet.has_error = True
                    packet.error_message = "its claimed file vanished before it was archived"
                    logger.error(f"{packet.filename} (row {packet.id}): {packet.error_message}")
                    continue

                if src:
                    # If direct routed (not for hub), copy to outbound first
                    # Not a quarantined one: it is no board's to collect (#416 F13).
                    if packet.dest_bbs_index != hub_index and not packet.has_error:
                        dst_outbound = hub_outbound_dir / src.name
                        shutil.copy2(src, dst_outbound)
                        logger.info(f"Direct routed packet {src.name} copied to outbound for BBS {packet.dest_bbs_index}")
                        # The file is this row's now: an older unread version
                        # for the same board can never be served (#416 F14).
                        service.db.query(Packet).filter(
                            Packet.league_id == packet.league_id,
                            Packet.filename == packet.filename,
                            Packet.dest_client_id == packet.dest_client_id,
                            Packet.id < packet.id,
                            Packet.processed_at.isnot(None),
                            Packet.downloaded_at.is_(None),
                            Packet.checksum != packet.checksum,
                        ).update({Packet.has_error: True,
                                  Packet.error_message: "superseded by a newer version of the packet"},
                                 synchronize_session=False)

                    # A copy: the claim stays until the rows are committed, so
                    # a hub that stops before the commit still has it to put
                    # back (#416 F11).
                    dst = hub_processed_dir / src.name
                    shutil.copy2(src, dst)
                    archived.add(name)
                    logger.info(f"Archived to hub processed: {src.name}")

            service.db.commit()
            for name in archived:
                try:
                    claimed[name].unlink(missing_ok=True)
                except OSError as exc:
                    logger.error(f"Could not remove the claim of {name} after archiving it: {exc}")

            # Step 4: Collect outbound packets from game outbound directory
            await service.collect_outbound_packets(league, run_id, game_outbound_dir)

            # Step 5: Run additional commands and ingest files
            await service.ingest_processing_files(install, run_id)

            # Step 6: Check what the game actually took.
            #
            # A healthy run consumes every packet handed to it -- the game deletes
            # each file as it ingests it. Anything still sitting here means the game
            # never saw it: a wrong or untraversable inbound path in BBS.CFG, or a
            # crash part-way through.
            #
            # Leave those files exactly where they are. The game's inbound folder is
            # where a packet legitimately waits until the game takes it, so once the
            # fault is fixed the next run picks it up with no operator action. This
            # used to unlink the whole directory, which threw away both the evidence
            # and the retry, and made a silently-ignored packet look identical to a
            # processed one. Re-offering a packet that *was* consumed is harmless:
            # both games detect duplicates.
            unconsumed = [f for f in delivered if f.exists()]
            if unconsumed:
                names = ", ".join(f.name for f in unconsumed)
                logger.warning(
                    f"{len(unconsumed)} packet(s) left unconsumed by {game_type} "
                    f"league {league_id}: {names}. The game did not ingest them - "
                    f"check the inbound path in BBS.CFG. They stay in "
                    f"{game_inbound_dir} and will be retried on the next run."
                )
            service._unconsumed_count += len(unconsumed)


            return dosemu_result

        except Exception as e:
            # Nothing half done may reach the run's own commit: rows marked
            # processed whose files go back to inbound would never run (#416 F15).
            try:
                service.db.rollback()
            except Exception as exc:
                logger.error(f"Could not roll back after {game_type} failed: {exc}")
            logger.error(f"Error processing {game_type}: {e}")
            return {"status": "error", "error": str(e)}
        finally:
            self._unclaim(claimed, claim_dir, hub_inbound_dir, hub_processed_dir)

    @staticmethod
    def _unclaim(claimed: dict, claim_dir: Path, inbound: Path, processed: Path) -> None:
        """Put back in hub inbound what this batch claimed and didn't archive
        (the game failed, or the run stopped), for the next batch. If a newer
        upload has taken the name meanwhile, the claimed copy goes to hub
        processed beside it, renamed, so neither is lost. Never raises."""
        for path in claimed.values():
            try:
                if not path.exists():
                    continue
                if _find(inbound, path.name) is None:
                    # Create-if-absent, never an overwriting rename: an upload
                    # may publish the name between the look and the move
                    # (#416 F6), and the newer file wins.
                    try:
                        os.link(path, inbound / path.name)
                    except FileExistsError:
                        pass
                    else:
                        path.unlink()
                        continue
                processed.mkdir(parents=True, exist_ok=True)
                kept = processed / f"{path.name}.superseded-{claim_dir.name}"
                os.replace(path, kept)
                logger.warning(f"{path.name}: a newer upload took its name while the run "
                               f"that claimed it failed; the older copy is kept as {kept}")
            except OSError as exc:
                logger.error(f"Could not put back {path} after the run: {exc}")
        try:
            claim_dir.rmdir()
        except OSError:
            pass

    @staticmethod
    def committed_in(db):
        """For recover_claims: a claim is already archived when a processed
        row has its name and bytes and no pending row does. A pending row
        wins: the same packet sent again after an older copy was processed
        still needs its file (#416 F12)."""
        def committed(name, digest) -> bool:
            matching = db.query(Packet.id).filter(
                Packet.filename == name, Packet.checksum == digest)
            if matching.filter(Packet.processed_at.is_(None)).first() is not None:
                return False
            return matching.filter(Packet.processed_at.isnot(None)).first() is not None
        return committed

    @classmethod
    def recover_claims(cls, data_dir, committed=None) -> int:
        """At startup, before any run: put back what runs claimed and never
        archived or returned (the hub stopped mid-run, #416 F4), so the next
        run finds it. A claim whose run committed it already (the hub stopped
        between the commit and removing the claim, F11) is only removed: it is
        archived. `committed(name, sha256)` says which those are. Returns the
        files looked at. Never raises."""
        root = Path(data_dir) / "packets"
        claims = root / "claimed"
        seen = 0
        try:
            folders = [f for f in claims.iterdir() if f.is_dir() and not f.is_symlink()]
        except OSError:
            return 0
        for folder in folders:
            try:
                files = {p.name.upper(): p for p in folder.iterdir()
                         if p.is_file() and not p.is_symlink()}
            except OSError as exc:
                logger.error(f"Could not read abandoned claims in {folder}: {exc}")
                continue
            for key, path in list(files.items()):
                try:
                    digest = hashlib.sha256(path.read_bytes()).hexdigest()
                    if committed is not None and committed(path.name.upper(), digest):
                        path.unlink()
                        del files[key]
                except Exception as exc:
                    logger.error(f"Could not check the abandoned claim {path}: {exc}")
            if files:
                logger.warning(f"Putting back {len(files)} file(s) claimed by run "
                               f"{folder.name}, which never finished")
            seen += len(files)
            (root / "inbound").mkdir(parents=True, exist_ok=True)
            cls._unclaim(files, folder, root / "inbound", root / "processed")
        return seen

    @staticmethod
    def _find_ignored(league: League, run_id: int, output: str, consumed: list) -> None:
        """Mark the packets the game ignored as duplicates. Never fatal: a
        transcript this can't read costs the marks, not the run."""
        from backend.services import game_ignored
        try:
            ignored, unaccounted = game_ignored.find(output, consumed, league.game_type)
            game_ignored.mark(ignored, run_id)
        except Exception as exc:  # pragma: no cover - defensive
            logger.warning(f"Could not tell which files {league.full_id}'s game ignored: {exc}")
            return
        for i in ignored:
            logger.warning(
                f"{league.full_id}: the hub's game ignored {i.packet.filename} as a duplicate"
                + (f" of {i.duplicate_of}" if i.duplicate_of else " of a file it read before")
                + f" (run {run_id}); it held "
                + (", ".join(f"{r['type']} {r['src']}->{r['dst']}" for r in i.records) or "nothing"))
        for node in sorted(unaccounted):
            logger.warning(f"{league.full_id}: the hub's game ignored a file from node {node} "
                           f"as a duplicate (run {run_id}), and the files it was given don't "
                           f"say which: none, or more than one, is missing from its transcript")

    @staticmethod
    def _report_listing_command(
        label: str, result: dict, game_dir: Path | None, filename: str, started: float
    ):
        """Log the outcome of a command whose real product is a listing file.

        A run counts as good when the file was written during it, whatever the
        exit code. Only a run that left the file untouched is a failure, and
        then the warning says so - the stale copy is still ingested below.
        """
        listing = _find(game_dir, filename) if game_dir else None
        # 2 s of slack: DOS file times have 2-second resolution.
        fresh = listing is not None and listing.stat().st_mtime >= started - 2

        if result["status"] == "success" and (fresh or game_dir is None):
            return
        if fresh:
            logger.debug(
                f"{label} command exited {result.get('returncode')} "
                f"but wrote {listing.name}; treating as success"
            )
            return

        cause = result.get("error") or f"status {result['status']}"
        if game_dir is None:
            logger.warning(f"{label} command failed: {cause}")
        elif listing is None:
            logger.warning(f"{label} command failed, no {filename} in {game_dir}: {cause}")
        else:
            logger.warning(
                f"{label} command did not refresh {listing.name}; "
                f"the previous copy will be ingested: {cause}"
            )

    async def ingest_processing_files(self, service, install, run_id: int):
        """
        Run scores, routes, and bbsinfo commands, then ingest their output files
        """
        game_type, league_id = install.game.code, install.full_id[:-1]
        league_db_id = install.league_db_id
        logger.info(f"Running additional commands for {game_type} league {league_id}...")

        # Run scores command
        logger.info("Running scores command...")
        scores_result = await service.dosemu_runner.run_scores_command(install)
        if scores_result["status"] != "success":
            logger.warning(f"Scores command failed: {scores_result.get('error', 'Unknown error')}")

        # Run routes and bbsinfo commands.
        #
        # These are judged by the file they write, not by exit code: BRE and FE
        # end ROUTEINFO and BBSINFO with DOS errorlevel 1 even when they succeed
        # (every production transcript does), so since `script -e` began passing
        # the real exit code through, a working run logged two "failed" warnings.
        game_dir = install.folder

        logger.info("Running routes command...")
        started = time.time()
        routes_result = await service.dosemu_runner.run_routes_command(install)
        self._report_listing_command("Routes", routes_result, game_dir, "routes.lst", started)

        logger.info("Running bbsinfo command...")
        started = time.time()
        bbsinfo_result = await service.dosemu_runner.run_bbsinfo_command(install)
        self._report_listing_command("BBS info", bbsinfo_result, game_dir, "bbsinfo.lst", started)

        # Now ingest the files
        logger.info("Ingesting output files...")

        def store(path: Path, file_type: str, label: str) -> None:
            try:
                file_data = path.read_text(errors="replace")
                service.db.add(ProcessingRunFile(
                    processing_run_id=run_id,
                    league_id=league_db_id,
                    file_type=file_type,
                    filename=path.name,  # the name as found
                    file_data=file_data,
                    file_size=len(file_data),
                ))
                logger.info(f"Ingested {label} file: {path.name}")
            except Exception as e:
                logger.error(f"Error ingesting {label} file {path.name}: {e}")

        scores_dir = install.scores
        if scores_dir is not None and scores_dir.is_dir():
            for filename in SCORE_FILES:
                file_path = _find(scores_dir, filename)
                if file_path:
                    store(file_path, "score", "score")
                else:
                    logger.debug(f"Score file not found: {filename}")

        if game_dir is not None:
            for listing, file_type, label in (("routes.lst", "routes", "routes"),
                                              ("bbsinfo.lst", "bbsinfo", "bbsinfo")):
                path = _find(game_dir, listing)
                if path:
                    store(path, file_type, label)
                else:
                    logger.debug(f"{label} file not found: {listing}")

        service.db.commit()
        logger.info("File ingestion complete")

    # -- what the game wrote --------------------------------------------------

    async def collect_outbound(self, service, league: League, run_id: int, outbound_dir: Path):
        """Collect the packets the league's game wrote, and its nodelist.

        Only this league's: a packet or nodelist named for any other league is
        moved aside by quarantine() and never routed. With one folder per league
        nothing else belongs here, so a foreign file means a game that believes
        it is another league (a wrong number in its bbs.cfg), which is exactly
        when routing it would put packets into the wrong league.
        """
        game = game_for_letter(league.game_type)
        hub_index = hub_hex(service.config)  # as packet names write it (#378)

        for packet_file in sorted(outbound_dir.glob("*")):
            if not packet_file.is_file():
                continue

            owner = nodelist_game(packet_file.name)
            if owner:
                if (owner.letter, owner.nodelist_league(packet_file.name)) != (game.letter, league.league_id):
                    quarantine(service, league, run_id, packet_file,
                               "a nodelist for another league")
                    continue
                await self.handle_nodelist_file(service, packet_file, game.code)
                continue

            try:
                packet_info = parse_packet_filename(packet_file.name)
                if not packet_info:
                    logger.warning(f"Not collecting {packet_file.name}: not a packet's name")
                    continue
                if (packet_info["game_type"], packet_info["league_id"]) != (game.letter, league.league_id):
                    quarantine(service, league, run_id, packet_file,
                               f"a packet for league {packet_info['league_id']}{packet_info['game_type']}")
                    continue

                # The game's own (it is the hub): nothing to route
                if packet_info["dest_bbs_index"] == hub_index:
                    continue

                target = league

                # Read file
                content = packet_file.read_bytes()
                file_hash = hashlib.sha256(content).hexdigest()

                # Normalize filename to uppercase (DOS convention)
                normalized_filename = packet_file.name.upper()

                # Move to hub outbound directory
                data_dir = service.config.get("server", {}).get("data_dir", "./data")
                hub_outbound_dir = Path(data_dir) / "packets" / "outbound"
                hub_outbound_dir.mkdir(parents=True, exist_ok=True)

                # The newest row under this name. Still pending: BRE has rewritten
                # that same packet in place (it grows under a stable name), so
                # update it. Already downloaded: the sequence number has wrapped and
                # this is a new packet -- give it its own row, as uploads get, so
                # the old one's history (when it was written and taken) survives.
                existing = (
                    service.db.query(Packet)
                    .filter(Packet.filename == normalized_filename)
                    .order_by(Packet.id.desc())
                    .first()
                )
                # downloaded_at too: rows from January 2026 have it set with
                # is_downloaded still false, and must not take a new packet's place.
                if existing is not None and (existing.is_downloaded
                                             or existing.downloaded_at is not None):
                    existing = None
                holder = board_clients(service.db, target.id).get(
                    packet_info["dest_bbs_index"].upper())
                # A rewrite carries what was pending for the row's owner. If the
                # board changed hands meanwhile, it is neither the owner's to
                # have (it left) nor the new holder's: keep it out of outbound,
                # and the old row out of every queue (#416 F3).
                if existing is not None and existing.dest_client_id != holder:
                    existing.has_error = True
                    existing.error_message = QUARANTINED_HANDS_CHANGED
                    service.db.commit()
                    quarantine(service, league, run_id, packet_file,
                               f"{QUARANTINED_HANDS_CHANGED} (row {existing.id})")
                    continue

                # Check for case-insensitive duplicate in destination
                existing_file = _find(hub_outbound_dir, normalized_filename)
                if existing_file:
                    # Overwrite old file (sequence wraparound case)
                    existing_file.unlink()
                    logger.debug(f"Overwriting old outbound file: {existing_file.name}")

                dest = hub_outbound_dir / normalized_filename
                # shutil.move, not Path.rename: the game folder and the hub's
                # data dir are separate paths in config and need not share a
                # filesystem. rename() raises EXDEV when they don't.
                shutil.move(str(packet_file), str(dest))

                if existing:
                    # Update the pending packet with its rewritten contents
                    existing.source_bbs_index = packet_info["source_bbs_index"]
                    existing.dest_bbs_index = packet_info["dest_bbs_index"]
                    existing.sequence_number = packet_info["sequence_number"]
                    # Its owner stays: the check above made sure it still holds the board.
                    existing.file_size = len(content)
                    existing.checksum = file_hash
                    existing.processing_run_id = run_id
                    existing.processed_at = utcnow()
                    existing.is_processed = True
                    existing.file_data = None  # the file on disk is the packet now
                    logger.info(f"Updated pending outbound packet: {normalized_filename} (seq: {packet_info['sequence_number']})")
                    packet = existing
                else:
                    # Create new packet record (file stored on disk at hub_outbound_dir)
                    packet = Packet(
                        filename=normalized_filename,
                        league_id=target.id,
                        source_bbs_index=packet_info["source_bbs_index"],
                        dest_bbs_index=packet_info["dest_bbs_index"],
                        sequence_number=packet_info["sequence_number"],
                        dest_client_id=holder,
                        file_size=len(content),
                        checksum=file_hash,
                        processing_run_id=run_id,
                        processed_at=utcnow(),
                        is_processed=True,
                    )
                    service.db.add(packet)
                    logger.info(f"Collected outbound: {normalized_filename}")

                service.db.commit()
                # A relayed attack is repacked here; this is the hop to its target.
                record_safely(service.db, packet, content)

            except Exception as e:
                logger.error(f"Error collecting {packet_file.name}: {e}")

    async def handle_nodelist_file(self, service, nodelist_file: Path, game_type: str):
        """
        Handle nodelist files (BRNODES.<league> or FENODES.<league>)
        These are hub-generated files that all clients should download
        """
        # Extract league ID from filename (e.g., BRNODES.013 -> 013)
        # Always normalize to uppercase for consistency
        filename_upper = nodelist_file.name.upper()
        nodelist_owner = nodelist_game(filename_upper)
        if not nodelist_owner:
            logger.warning(f"Invalid nodelist filename: {nodelist_file.name}")
            return
        league_number = nodelist_owner.nodelist_league(filename_upper)

        # Create nodelists directory structure: data_dir/nodelists/<game_type>/<league_id>/
        data_dir = service.config.get("server", {}).get("data_dir", "./data")
        nodelists_dir = Path(data_dir) / "nodelists" / game_type.lower() / league_number
        nodelists_dir.mkdir(parents=True, exist_ok=True)

        # Always use uppercase filename for consistency
        dest = nodelists_dir / filename_upper

        # Check for case-insensitive duplicate in destination
        existing_file = _find(nodelists_dir, filename_upper)
        if existing_file and existing_file != dest:
            # Remove old version with different case
            existing_file.unlink()
            logger.info(f"Removed old nodelist: {existing_file.name}")

        # Move and rename to uppercase. shutil.move for the same reason as the
        # outbound collector: this crosses from the game folder into the hub's
        # data dir, which may be a different filesystem.
        shutil.move(str(nodelist_file), str(dest))
        logger.info(f"Updated nodelist: {dest.name} for league {league_number}")

        # Find the league in the database
        letter = nodelist_owner.letter
        league = service.db.query(League).filter(
            League.league_id == league_number,
            League.game_type == letter
        ).first()

        if not league:
            logger.warning(f"League {league_number}{letter} not found in database, skipping packet creation")
            return
        publish_nodelist(service.db, data_dir, league, nodelist_owner, dest)

    # -- nodelist ---------------------------------------------------------------

    def generate_nodelist(self, db, config, league: League):
        """Write the nodelist and put it in the hub game's nodes file; the game
        sends it to the members on its next run (see nodelist_generator)."""
        from backend.services.nodelist_generator import NodelistGenerator
        data_dir = config.get("server", {}).get("data_dir", "./data")
        generator = NodelistGenerator(db, data_dir, config.get("hub", {}), config)
        dest = generator.generate(league.id)
        if dest is not None:
            return dest, generator.problems
        if not (league.hub_fidonet_address or "").strip():
            return None, [
                "League has no hub_fidonet_address, so the hub's own node entry "
                "and its HOST routing line cannot be written. Set it first; the "
                "existing nodelist has been left untouched."
            ]
        return None, [f"{league.full_id}: the nodelist could not be generated; the hub's "
                      f"log says why"]

    # -- client config ----------------------------------------------------------

    def config_toml_league(self, entry) -> list[str]:
        from backend.services.claim_links import _toml_str
        host = f"/CHANGE-ME/.dosemu/drive_c/doors/{entry.folder.lower()}"
        dos = "C:\\CHANGE-ME\\DOORS\\" + entry.folder
        return [
            f"[leagues.{entry.code}.{entry.number}]",
            "enabled = true",
            f"bbs_index = {entry.bbs_index}  # assigned by the hub; do not change",
            f"outbound_dir = {_toml_str(host + '/OUTBOUND')}",
            f"inbound_dir = {_toml_str(host + '/INBOUND')}",
            "# The game's folder as Linux sees it, and the same folder as DOS sees it.",
            f"game_folder = {_toml_str(host)}",
            f"game_dos_path = {_toml_str(dos)}",
            f"game_command = {_toml_str(entry.code)}",
            'maintenance_args = "PLANETARY"',
        ]

    def config_psd1_league(self, entry) -> list[str]:
        from backend.services.claim_links import _psd1_str
        folder = "C:\\CHANGE-ME\\DOORS\\" + entry.folder
        outbound, inbound = folder + "\\OUTBOUND", folder + "\\INBOUND"
        return [
            "        @{",
            f"            Game            = {_psd1_str(entry.code)}",
            f"            Number          = {_psd1_str(entry.number)}",
            "            Enabled         = $true",
            f"            BbsIndex        = {entry.bbs_index}  # assigned by the hub; do not change",
            f"            OutboundDir     = {_psd1_str(outbound)}",
            f"            InboundDir      = {_psd1_str(inbound)}",
            f"            GameFolder      = {_psd1_str(folder)}",
            f"            GameCommand     = {_psd1_str(entry.code)}",
            "            MaintenanceArgs = 'PLANETARY'",
            "        }",
        ]
