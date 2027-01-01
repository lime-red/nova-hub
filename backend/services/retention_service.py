"""Honour `[processing] retention_days`.

The setting has shipped in `config.toml.example` since the beginning and been
parsed into `ProcessingConfig` the whole time, and nothing has ever read it.
An operator reading that config had every reason to believe old data was pruned
at thirty days. It never was: production reached 478 MB across eight months,
92% of it older than the retention window it thought it had, growing ~700 MB a
year with no ceiling. A setting that lies is worse than no setting.

**Two-tier, not delete.** What is big and what is worth keeping are not the same
rows -- they are different *columns* of the same rows:

| | |
|---|---|
| `processing_runs` | 267 MB, essentially all of it `dosemu_log` |
| `processing_run_files` | 179 MB over 170k rows, essentially all `file_data` |
| `packets` | 8 MB |

So retention drops the bulk text and keeps the row. Run history, counts, exit
codes, per-league attribution and the sequence record all survive; the 18 KB
transcript of a run nobody has looked at since February does not. `file_size`
is left as it was, so the row still says how big the thing was.

No *row* is deleted outright. That is deliberate: every id stays valid, no
foreign key is orphaned, and a purge cannot cascade into data somebody still
needs. It also means the pass is re-runnable and its effect is monotonic.

**The same setting has a filesystem half.** `dosemu_runner` writes every
transcript to `<data_dir>/logs/dosemu/*.log` before `processing_service` reads it
into `ProcessingRun.dosemu_log`, so the text exists twice. Blanking the column
and leaving the file behind honours the setting only halfway, which is how
production accumulated 53,930 log files and 860 MB over eight months while the
database tier was working correctly. Aged log files are therefore deleted -- and
here deletion is right, because the file is the bulk content, there is no row to
preserve, and anything still inside the window keeps both copies.

**Immortal Barons packets are the one exception to "no row is deleted" (#210).**
A BRE or FE league writes a few dozen packet rows a day; production's IB league
wrote 12,400, one per board for every broadcast, and by its fortieth day they
were 451k of the table's 478k rows. Nothing reads a delivered IB packet row
again once it has left the few newest per board that the League Status page
reads, and the hub's game keeps its own record of every board, so the rows
themselves are what goes. After `[processing] packet_retention_days` (14 by
default) a row goes once it is delivered: downloaded by its board, or, for the
hub's own copy, processed by the hub's game. A row still waiting is kept however
old, and so is any row an attack or traffic sighting, a realm name or a game's
settings point at: the analysis lives in those tables and survives the packets
it came from. The files go on the same window, once no board is still waiting
for them. Measured on a copy of production's database (2026-12-06): 30 days
would have left 405k rows, 14 left 211k and 7 left 125k.

**Run history is the other exception (#223).** Blanking kept every run and
every generated-file row, and those grew by about 560 runs and 950 file rows a
day for good. So:

- A file row goes once its body has been blanked: past `retention_days`, the row
  says only a name and a size about a run whose transcript is gone too.
- A run older than `[processing] run_history_days` (90 by default) is counted
  into `processing_run_days`, one row per day for the whole hub and one per
  league it worked on, and then deleted. Its movement items stay, unlinked
  (they are kept to look further back than the run); the packets it carried
  forget it. A run a game reset points at is kept, so the reset's link works.
"""

from datetime import datetime, timedelta, timezone
from pathlib import Path

from sqlalchemy import func, text

from backend.core.clock import utcnow
from backend.logging_config import get_logger
from backend.services import discarded_packets, refused_uploads
from backend.services.league_utils import deliverable
from backend.models.database import (
    AttackSighting,
    GameReset,
    LeagueGameSettings,
    Packet,
    ProcessingRun,
    ProcessingRunDay,
    ProcessingRunFile,
    ProcessingRunItem,
    ProcessingRunLeague,
    RealmName,
    TrafficSighting,
)

logger = get_logger(context="retention")

DEFAULT_BATCH_SIZE = 500
# Days to keep a delivered packet of a game whose names never repeat (IB): its
# row and its file. See the module docstring for the measurements behind it.
DEFAULT_PACKET_DAYS = 14

# Days of processing runs to keep one by one; older ones are counted by day.
DEFAULT_RUN_DAYS = 90

# Tables whose rows point at a packet, so the packet row stays while they do.
PACKET_REFERENCES = (AttackSighting, TrafficSighting, RealmName, LeagueGameSettings)

# What gets blanked, in the form (model, column, human name).
TIERS = (
    (ProcessingRun, "dosemu_log", "processing run transcripts"),
    (ProcessingRun, "stdout_log", "processing run stdout"),
    (ProcessingRun, "stderr_log", "processing run stderr"),
    (ProcessingRunFile, "file_data", "generated file contents"),
)

_TIMESTAMP = {
    ProcessingRun: "started_at",
    ProcessingRunFile: "created_at",
}

# The directories on disk this service will touch, relative to data_dir, and
# the only suffix it will remove from them. Both are deliberately narrow: this
# is the single place in the codebase that deletes operator files, so it should
# be impossible to point somewhere else by accident. logs/native is where a game
# that is not a DOS door (Immortal Barons) leaves its run logs.
LOG_SUBDIR = ("logs", "dosemu")
LOG_SUBDIRS = (LOG_SUBDIR, ("logs", "native"))
LOG_SUFFIX = ".log"

# Packet files of a game whose names never repeat (Immortal Barons, #100). A
# BRE or FE name wraps at 000-999 and overwrites itself, which bounds those
# directories; these grow by one file per packet for ever. Only names that
# parse as such a game's packet are ever touched.
PACKET_SUBDIRS = (("packets", "outbound"), ("packets", "processed"))


class RetentionService:
    """Drop aged bulk content in bounded batches.

    Construct with a session and the number of days to keep. `retention_days`
    of 0 (or less) disables the pass entirely -- that is the "keep everything"
    setting, and it is honoured rather than ignored.
    """

    def __init__(
        self,
        db,
        retention_days: int,
        batch_size: int = DEFAULT_BATCH_SIZE,
        data_dir: str | Path | None = None,
        packet_days: int = DEFAULT_PACKET_DAYS,
        hub: str = "01",
        run_days: int = DEFAULT_RUN_DAYS,
    ):
        self.db = db
        self.retention_days = retention_days
        self.batch_size = max(1, batch_size)
        # Optional so that every existing caller and test keeps working and
        # simply does no filesystem work.
        self.data_dir = Path(data_dir) if data_dir else None
        # 0 or less keeps IB packets, rows and files, for ever.
        self.packet_days = packet_days
        # The hub's own board: its copy of a packet is never downloaded.
        self.hub = hub
        # 0 or less keeps every run.
        self.run_days = run_days

    @property
    def enabled(self) -> bool:
        return self.retention_days > 0

    @property
    def log_dir(self) -> Path | None:
        """Where dosemu transcripts land, or None if this service has no data_dir."""
        if self.data_dir is None:
            return None
        return self.data_dir.joinpath(*LOG_SUBDIR)

    @property
    def log_dirs(self) -> list[Path]:
        """Every directory of run logs: dosemu's transcripts and native games' logs."""
        if self.data_dir is None:
            return []
        return [self.data_dir.joinpath(*sub) for sub in LOG_SUBDIRS]

    def cutoff(self, now: datetime | None = None) -> datetime:
        # Rows are stamped with utcnow(), so compare in the same frame.
        return (now or utcnow()) - timedelta(days=self.retention_days)

    def run_cutoff(self, now: datetime | None = None) -> datetime | None:
        """Where runs are rolled up by day, or None when every run is kept."""
        if self.run_days <= 0:
            return None
        return (now or utcnow()) - timedelta(days=self.run_days)

    def packet_cutoff(self, now: datetime | None = None) -> datetime | None:
        """Where IB packets age out, or None when they are kept for ever."""
        if self.packet_days <= 0:
            return None
        return (now or utcnow()) - timedelta(days=self.packet_days)

    def preview(self) -> dict:
        """What a purge would do, without doing it.

        Required before the first production run: this deletes, and the point of
        rehearsing is to see the number before trusting it.
        """
        if not self.enabled:
            return {"enabled": False, "tiers": {}, "rows": 0, "bytes": 0}

        cutoff = self.cutoff()
        tiers, total_rows, total_bytes = {}, 0, 0
        for model, column, label in TIERS:
            col = getattr(model, column)
            rows, size = self.db.query(
                func.count(col), func.coalesce(func.sum(func.length(col)), 0)
            ).filter(
                getattr(model, _TIMESTAMP[model]) < cutoff, col.isnot(None)
            ).one()
            tiers[label] = {"rows": rows or 0, "bytes": int(size or 0)}
            total_rows += rows or 0
            total_bytes += int(size or 0)

        files, file_bytes = self._aged_logs(cutoff)
        packets, packet_bytes = self._aged_packet_files(self.packet_cutoff())
        packet_rows = self._count_packet_rows(self.packet_cutoff())
        # The file rows blanked by this pass go too, so count those as well.
        file_rows = self.db.query(func.count(ProcessingRunFile.id)).filter(
            ProcessingRunFile.created_at < cutoff).scalar() or 0
        run_cutoff = self.run_cutoff()
        runs = self._aged_runs(run_cutoff).count() if run_cutoff else 0
        refused_files, refused_bytes = refused_uploads.preview_refused(
            self.data_dir, self.packet_cutoff())
        discarded_files, discarded_bytes = discarded_packets.preview_discarded(
            self.data_dir, self.packet_cutoff())
        return {
            "refused_files": refused_files,
            "refused_bytes": refused_bytes,
            "discarded_files": discarded_files,
            "discarded_bytes": discarded_bytes,
            "enabled": True,
            "retention_days": self.retention_days,
            "cutoff": cutoff,
            "tiers": tiers,
            "rows": total_rows,
            "bytes": total_bytes,
            "log_files": len(files),
            "log_bytes": file_bytes,
            "packet_files": len(packets),
            "packet_bytes": packet_bytes,
            "packet_days": self.packet_days,
            "packet_rows": packet_rows,
            "file_rows": file_rows,
            "run_days": self.run_days,
            "runs_rolled_up": runs,
        }

    def purge(self) -> dict:
        """Blank aged bulk columns. Returns the same shape as preview()."""
        if not self.enabled:
            logger.debug("retention disabled (retention_days <= 0); nothing purged")
            return {"enabled": False, "tiers": {}, "rows": 0, "bytes": 0}

        cutoff = self.cutoff()
        tiers, total_rows, total_bytes = {}, 0, 0

        for model, column, label in TIERS:
            rows, freed = self._purge_column(model, column, cutoff)
            tiers[label] = {"rows": rows, "bytes": freed}
            total_rows += rows
            total_bytes += freed

        log_files, log_bytes = self.purge_logs(cutoff)
        packet_rows = self.purge_packet_rows()
        packet_files, packet_bytes = self.purge_packet_files()
        # Copies of refused IB uploads (#296) age with the packets.
        refused_files, refused_bytes = refused_uploads.purge_refused(
            self.data_dir, self.packet_cutoff())
        if refused_files:
            logger.info(f"retention: deleted {refused_files} kept copy(ies) of refused "
                        f"uploads, {refused_bytes} bytes, older than {self.packet_days} day(s)")
        # Held IB packets an admin discarded (#417) age with the packets too.
        discarded_files, discarded_bytes = discarded_packets.purge_discarded(
            self.data_dir, self.packet_cutoff())
        if discarded_files:
            logger.info(f"retention: deleted {discarded_files} discarded held packet(s), "
                        f"{discarded_bytes} bytes, older than {self.packet_days} day(s)")
        file_rows = self.purge_file_rows(cutoff)
        runs = self.roll_up_runs()

        if file_rows or runs:
            logger.info(
                f"retention: deleted {file_rows} blanked generated-file row(s), and "
                f"rolled {runs} run(s) older than {self.run_days} day(s) up by day")
        if total_rows or log_files or packet_files or packet_rows:
            logger.info(
                f"retention: cleared {total_rows} aged value(s), "
                f"{total_bytes / 1_048_576:.1f} MB, and deleted {log_files} aged "
                f"log file(s), {log_bytes / 1_048_576:.1f} MB, older than "
                f"{cutoff.isoformat()}; and {packet_rows} delivered packet row(s) and "
                f"{packet_files} packet file(s), {packet_bytes / 1_048_576:.1f} MB, "
                f"of games whose packet names never repeat, older than "
                f"{self.packet_days} day(s)"
            )
        return {
            "enabled": True,
            "retention_days": self.retention_days,
            "cutoff": cutoff,
            "tiers": tiers,
            "rows": total_rows,
            "bytes": total_bytes,
            "log_files": log_files,
            "log_bytes": log_bytes,
            "packet_files": packet_files,
            "packet_bytes": packet_bytes,
            "packet_days": self.packet_days,
            "packet_rows": packet_rows,
            "refused_files": refused_files,
            "refused_bytes": refused_bytes,
            "discarded_files": discarded_files,
            "discarded_bytes": discarded_bytes,
            "file_rows": file_rows,
            "run_days": self.run_days,
            "runs_rolled_up": runs,
        }

    def _purge_column(self, model, column: str, cutoff: datetime) -> tuple[int, int]:
        """One column, in batches, committing as it goes.

        Batching matters on a database this size: production has 13,000 aged runs
        and 156,000 aged file rows, and a single statement would hold a write
        lock across all of them while the hub is trying to process packets. Each
        batch is its own transaction, so an interrupted purge leaves a consistent
        database and simply resumes where it stopped next time.
        """
        col = getattr(model, column)
        stamp = getattr(model, _TIMESTAMP[model])
        rows_done, bytes_done = 0, 0

        while True:
            batch = self.db.query(model.id, func.length(col)).filter(
                stamp < cutoff, col.isnot(None)
            ).limit(self.batch_size).all()
            if not batch:
                break

            ids = [row[0] for row in batch]
            bytes_done += sum(int(row[1] or 0) for row in batch)
            self.db.query(model).filter(model.id.in_(ids)).update(
                {col: None}, synchronize_session=False
            )
            self.db.commit()
            rows_done += len(ids)

        return rows_done, bytes_done

    @staticmethod
    def _cutoff_ts(cutoff: datetime) -> float:
        # cutoff comes from utcnow(), which is naive -- .timestamp() on a naive
        # datetime reads it as *local* time, which would shift the window by the
        # host's UTC offset. Say the frame explicitly so the comparison against
        # st_mtime (epoch seconds, UTC) is right wherever this runs.
        return cutoff.replace(tzinfo=timezone.utc).timestamp()

    def _aged_logs(self, cutoff: datetime) -> tuple[list[Path], int]:
        """Log files older than the cutoff, and their total size.

        Age comes from the file's own mtime rather than from its name. The names
        do carry a timestamp, but a name is a claim and a stat is a fact, and a
        file whose name will not parse should not therefore become immortal.
        """
        cutoff_ts = self._cutoff_ts(cutoff)
        aged, total = [], 0
        for log_dir in self.log_dirs:
            if not log_dir.is_dir():
                continue
            for entry in log_dir.iterdir():
                # No recursion, no symlink following, nothing but plain .log files
                # directly in this directory.
                if entry.suffix != LOG_SUFFIX or entry.is_symlink() or not entry.is_file():
                    continue
                try:
                    stat = entry.stat()
                except OSError:
                    continue
                if stat.st_mtime < cutoff_ts:
                    aged.append(entry)
                    total += stat.st_size
        return aged, total

    @staticmethod
    def _expiring_games() -> list:
        """The games whose packet names never repeat, so whose packets expire."""
        from backend.services.games import GAMES
        from backend.services.providers import provider_for

        return [g for g in GAMES if provider_for(g.letter).expire_packet_files]

    def _aged_packet_files(self, cutoff: datetime | None) -> tuple[list[Path], int]:
        """Packet files of a never-repeating game, older than the cutoff.

        One still waiting in outbound for a board that has not downloaded it
        stays, however old: deleting it would lose the packet, not an archive
        copy of it. The hub's own row for the file does not count: the hub's
        game takes its copy from inbound, and that row is never downloaded, so
        counting it kept every member's broadcast for ever (#210).
        """
        if self.data_dir is None or cutoff is None:
            return [], 0
        expiring = self._expiring_games()
        if not expiring:
            return [], 0
        cutoff_ts = self._cutoff_ts(cutoff)
        aged, total = [], 0
        for sub in PACKET_SUBDIRS:
            directory = self.data_dir.joinpath(*sub)
            if not directory.is_dir():
                continue
            for entry in directory.iterdir():
                if entry.is_symlink() or not entry.is_file():
                    continue
                if not any(g.parse_packet_name(entry.name) for g in expiring):
                    continue
                try:
                    stat = entry.stat()
                except OSError:
                    continue
                if stat.st_mtime >= cutoff_ts:
                    continue
                # Only a board that can still collect it keeps it: a row with
                # no owner, or quarantined, never will be (#416 F7).
                if sub == ("packets", "outbound") and self.db.query(Packet.id).filter(
                        Packet.filename == entry.name.upper(),
                        Packet.dest_bbs_index != self.hub,
                        Packet.downloaded_at.is_(None),
                        Packet.dest_client_id.isnot(None),
                        deliverable()).first():
                    continue
                aged.append(entry)
                total += stat.st_size
        return aged, total

    def purge_packet_files(self, cutoff: datetime | None = None) -> tuple[int, int]:
        """Delete aged packet files of never-repeating games."""
        if not self.enabled:
            return 0, 0
        aged, _ = self._aged_packet_files(cutoff or self.packet_cutoff())
        deleted, freed = 0, 0
        for entry in aged:
            try:
                size = entry.stat().st_size
                entry.unlink()
            except OSError as e:
                logger.warning(f"retention: could not delete {entry.name}: {e}")
                continue
            deleted += 1
            freed += size
        return deleted, freed

    def _aged_packet_rows(self, cutoff: datetime):
        """The query for delivered packet rows of never-repeating games, older
        than the cutoff, that nothing else points at."""
        from backend.models.database import League

        letters = [g.letter for g in self._expiring_games()]
        leagues = self.db.query(League.id).filter(League.game_type.in_(letters))
        # Delivered, or never will be: quarantined, or made with no board to
        # collect it (#416 F7).
        delivered = (Packet.downloaded_at.isnot(None)
                     | ((Packet.dest_bbs_index == self.hub) & Packet.processed_at.isnot(None))
                     | (Packet.processed_at.isnot(None)
                        & (Packet.dest_client_id.is_(None) | (Packet.has_error == True))))  # noqa: E712
        q = self.db.query(Packet.id).filter(
            Packet.league_id.in_(leagues.scalar_subquery()),
            Packet.uploaded_at < cutoff,
            delivered,
        )
        for model in PACKET_REFERENCES:
            q = q.filter(~self.db.query(model.packet_id)
                         .filter(model.packet_id == Packet.id).exists())
        return q

    def _count_packet_rows(self, cutoff: datetime | None) -> int:
        if cutoff is None or not self._expiring_games():
            return 0
        return self._aged_packet_rows(cutoff).count()

    def purge_packet_rows(self, cutoff: datetime | None = None) -> int:
        """Delete delivered packet rows of never-repeating games, in batches.

        Walks forward by id so that a batch never rescans the rows an earlier
        one kept (a waiting row, a sighting's packet), and commits each batch,
        as `_purge_column` does, so the hub's own writes get their turn.
        """
        if not self.enabled:
            return 0
        cutoff = cutoff or self.packet_cutoff()
        if cutoff is None or not self._expiring_games():
            return 0
        deleted, after = 0, 0
        while True:
            ids = [row[0] for row in self._aged_packet_rows(cutoff)
                   .filter(Packet.id > after).order_by(Packet.id)
                   .limit(self.batch_size).all()]
            if not ids:
                break
            self.db.query(Packet).filter(Packet.id.in_(ids)).delete(
                synchronize_session=False)
            self.db.commit()
            deleted += len(ids)
            after = ids[-1]
        return deleted

    def purge_file_rows(self, cutoff: datetime | None = None) -> int:
        """Delete generated-file rows whose body retention has blanked.

        Only blanked ones: a body still there is inside the window, or was
        written by something else that wants it kept.
        """
        if not self.enabled:
            return 0
        cutoff = cutoff or self.cutoff()
        deleted = 0
        while True:
            ids = [i for (i,) in self.db.query(ProcessingRunFile.id).filter(
                ProcessingRunFile.created_at < cutoff,
                ProcessingRunFile.file_data.is_(None)).limit(self.batch_size)]
            if not ids:
                return deleted
            self.db.query(ProcessingRunFile).filter(ProcessingRunFile.id.in_(ids)).delete(
                synchronize_session=False)
            self.db.commit()
            deleted += len(ids)

    def _aged_runs(self, cutoff: datetime):
        """Finished runs older than the cutoff that no game reset points at."""
        reset_runs = self.db.query(GameReset.processing_run_id).filter(
            GameReset.processing_run_id.isnot(None))
        return self.db.query(ProcessingRun).filter(
            ProcessingRun.started_at < cutoff,
            ProcessingRun.status != "running",
            ProcessingRun.id.notin_(reset_runs.scalar_subquery()),
        )

    def roll_up_runs(self, cutoff: datetime | None = None) -> int:
        """Count aged runs into processing_run_days, then delete them.

        Each batch is one transaction: the counts go up in the same commit
        that deletes the runs they came from, so an interrupted pass neither
        loses a run nor counts one twice.
        """
        if not self.enabled:
            return 0
        cutoff = cutoff or self.run_cutoff()
        if cutoff is None:
            return 0
        done = 0
        while True:
            runs = (self._aged_runs(cutoff).order_by(ProcessingRun.id)
                    .limit(self.batch_size).all())
            if not runs:
                return done
            ids = [r.id for r in runs]
            leagues: dict[int, list[int]] = {}
            for rid, lid in self.db.query(ProcessingRunLeague.processing_run_id,
                                          ProcessingRunLeague.league_id).filter(
                    ProcessingRunLeague.processing_run_id.in_(ids)):
                leagues.setdefault(rid, []).append(lid)

            days: dict[tuple, dict] = {}
            for run in runs:
                day = (run.started_at or cutoff).date()
                own = {run.league_id} if run.league_id else set()
                for lid in [None, *sorted(own | set(leagues.get(run.id, [])))]:
                    _count(days.setdefault((day, lid), {}), run)
            for (day, lid), counts in days.items():
                row = self.db.query(ProcessingRunDay).filter(
                    ProcessingRunDay.day == day,
                    ProcessingRunDay.league_id.is_(None) if lid is None
                    else ProcessingRunDay.league_id == lid).first()
                if row is None:
                    row = ProcessingRunDay(day=day, league_id=lid,
                                           **{k: 0 for k in counts})
                    self.db.add(row)
                for k, v in counts.items():
                    setattr(row, k, (getattr(row, k) or 0) + v)

            for model in (ProcessingRunItem, Packet):
                self.db.query(model).filter(model.processing_run_id.in_(ids)).update(
                    {model.processing_run_id: None}, synchronize_session=False)
            for model in (ProcessingRunFile, ProcessingRunLeague):
                self.db.query(model).filter(model.processing_run_id.in_(ids)).delete(
                    synchronize_session=False)
            self.db.query(ProcessingRun).filter(ProcessingRun.id.in_(ids)).delete(
                synchronize_session=False)
            self.db.commit()
            self.db.expire_all()
            done += len(ids)

    def purge_logs(self, cutoff: datetime | None = None) -> tuple[int, int]:
        """Delete aged dosemu transcripts from disk.

        Failures are counted as skips, not raised: a log file that cannot be
        removed is a permissions problem for an operator, and it must not be able
        to abort a retention pass that has real database work left to do.
        """
        if not self.enabled or not self.log_dirs:
            return 0, 0

        aged, _ = self._aged_logs(cutoff or self.cutoff())
        deleted, freed = 0, 0
        for entry in aged:
            try:
                size = entry.stat().st_size
                entry.unlink()
            except OSError as e:
                logger.warning(f"retention: could not delete {entry.name}: {e}")
                continue
            deleted += 1
            freed += size
        return deleted, freed

    def vacuum(self) -> None:
        """Reclaim the freed pages.

        Separate from purge() and never automatic: VACUUM rebuilds the whole file
        and needs free disk equal to the finished database, and it takes an
        exclusive lock for the duration. That is an operator's decision, not a
        background task's.
        """
        logger.info("retention: VACUUM starting")
        self.db.commit()
        self.db.execute(text("VACUUM"))
        logger.info("retention: VACUUM complete")


_COUNTED = ("packets_processed", "packets_failed", "packets_unconsumed",
            "packets_quarantined")


def _count(counts: dict, run: ProcessingRun) -> None:
    """Add one run to a day's counts."""
    def add(key, n):
        counts[key] = counts.get(key, 0) + n
    add("runs", 1)
    add("completed", int(run.status == "completed"))
    add("failed", int(run.status == "failed"))
    # The console's problems filter: processing.py _problem_clause.
    add("problems", int(run.status == "failed" or bool(run.packets_unconsumed)
                        or bool(run.packets_quarantined)))
    for key in _COUNTED:
        add(key, getattr(run, key) or 0)


def _data_dir(config) -> str | None:
    """`[server] data_dir`, from either a parsed Config or the raw dict."""
    server = getattr(config, "server", None)
    if server is not None:
        return getattr(server, "data_dir", None)
    try:
        return (config or {}).get("server", {}).get("data_dir")
    except AttributeError:
        return None


def _hub(config) -> str:
    """`[hub] bbs_index` as packet rows store a board, from either form of config."""
    from backend.services.providers.base import index_hex

    hub = getattr(config, "hub", None)
    if hub is None and isinstance(config, dict):
        hub = config.get("hub")
    if isinstance(hub, dict):
        return index_hex(hub.get("bbs_index", "01"))
    return index_hex(getattr(hub, "bbs_index", "01"))


def from_config(db, config) -> RetentionService:
    """Build a service from a parsed `Config` or the raw dict."""
    data_dir = _data_dir(config)
    processing = getattr(config, "processing", None)
    if processing is not None:
        return RetentionService(
            db, processing.retention_days,
            getattr(processing, "retention_batch_size", DEFAULT_BATCH_SIZE),
            data_dir=data_dir,
            packet_days=getattr(processing, "packet_retention_days", DEFAULT_PACKET_DAYS),
            hub=_hub(config),
            run_days=getattr(processing, "run_history_days", DEFAULT_RUN_DAYS),
        )
    raw = (config or {}).get("processing", {})
    return RetentionService(
        db,
        raw.get("retention_days", 30),
        raw.get("retention_batch_size", DEFAULT_BATCH_SIZE),
        data_dir=data_dir,
        packet_days=raw.get("packet_retention_days", DEFAULT_PACKET_DAYS),
        hub=_hub(config),
        run_days=raw.get("run_history_days", DEFAULT_RUN_DAYS),
    )
