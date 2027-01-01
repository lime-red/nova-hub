"""Packets the hub's own BRE or FE threw away as duplicates (#402).

On dev on 31 Dec 2026, sj1 and sj2 (one nova-client daemon) wrote their first
packets after a reset in the same second, so with the same 12-byte header. The
hub's BRE read sj2's and logged "Duplicate File - Ignoring" for sj1's, the only
one with its Routing List. These tests rebuild that with made-up packets: the
real ones carry board names and players' messages.
"""
import datetime as dt
import hashlib
import json
import struct
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from backend.core.clock import utcnow
from backend.models.database import Packet, ProcessingRun
from backend.services import attack_trace, bre_packet, game_ignored, game_status, traffic_trace
from tests.test_attack_trace import HUB, db, league, store, t  # noqa: F401
from tests.test_league_status import _healthy_game, _listings, _status, bbsinfo, routes, world  # noqa: F401

RECON, ROUTING, DUMMY, PLAYERS = 0x02, 0x12, 0x11, 0x0D


def packet(header: bytes, records) -> bytes:
    """A file as BRE writes one: header, records (payloads with no 0xFD, so
    stored as they are), trailer."""
    body = b""
    for rtype, src, dst, payload in records:
        assert b"\xfd" not in payload
        body += (bytes([rtype]) + struct.pack("<H", len(payload)) + bytes([src, dst])
                 + bre_packet.record_crc(payload) + payload)
    return header + body + b"\x0f"


def line(rtype_name, src, dst, size) -> str:
    return (f"DeCompress:  Old:{size:5d}  New:{size:5d}  %:  0.0%  "
            f"Type: {rtype_name:<14} {src}-> {dst}")


def row(name: str) -> Packet:
    return Packet(filename=name, league_id=1, source_bbs_index=name[4:6],
                  dest_bbs_index=name[6:8], sequence_number=int(name[-3:]), file_size=1)


SAME = bytes.fromhex("f5b38f502522445c52b439d9")
OTHER = bytes.fromhex("90b38f50673e65787cb9cab4")

SJ2_FIRST = packet(SAME, [(RECON, 3, 1, b"r3" * 20), (ROUTING, 3, 1, b"x" * 30),
                          (DUMMY, 3, 2, b"dd")])
SJ1_FIRST = packet(SAME, [(RECON, 2, 1, b"r2" * 20), (ROUTING, 2, 1, b"y" * 31),
                          (DUMMY, 2, 3, b"dd")])
SJ1_OLD = packet(OTHER, [(RECON, 2, 1, b"q2" * 22), (PLAYERS, 2, 1, b"p" * 21),
                         (DUMMY, 2, 3, b"dd")])

# What BRE printed in run 9237, with these files' sizes: sj2's file, then the
# duplicate, then sj1's older file.
TRANSCRIPT = "\n".join([
    "■  Processing Incoming Data (May take a while)",
    "Processing Incoming Data from Node 3",
    line("Recon Update", 3, 1, 40), line("Routing List", 3, 1, 30), line("Dummy Data", 3, 2, 2),
    "Processing Incoming Data from Node 2",
    "Duplicate File - Ignoring",
    "Processing Incoming Data from Node 2",
    line("Recon Update", 2, 1, 44), line("Player List", 2, 1, 21), line("Dummy Data", 2, 3, 2),
    "■  Updating Routing Data",
])


def handed():
    return [(row("013B0201.005"), SJ1_OLD), (row("013B0201.001"), SJ1_FIRST),
            (row("013B0301.001"), SJ2_FIRST)]


# ── reading the transcript ────────────────────────────────────────────────

def test_the_duplicate_belongs_to_the_node_line_before_it():
    assert game_ignored.ignoring_nodes(TRANSCRIPT) == {2}


def test_a_repainted_screen_is_still_one_node():
    assert game_ignored.ignoring_nodes(TRANSCRIPT + "\n" + TRANSCRIPT) == {2}


def test_a_run_with_no_duplicate_ignores_nothing():
    clean = TRANSCRIPT.replace("Duplicate File - Ignoring", "")
    assert game_ignored.ignoring_nodes(clean) == set()
    # Even with a file whose records the transcript never lists.
    assert game_ignored.find(clean, handed(), "B") == ([], set())


# ── which file ────────────────────────────────────────────────────────────

def test_the_file_left_unread_is_the_ignored_one_and_names_its_twin():
    ignored, unaccounted = game_ignored.find(TRANSCRIPT, handed(), "B")
    assert unaccounted == set()
    assert [(i.packet.filename, i.duplicate_of) for i in ignored] == [("013B0201.001", "013B0301.001")]
    assert [(r["type"], r["src"], r["dst"]) for r in ignored[0].records] == [
        ("Recon Update", 2, 1), ("Routing List", 2, 1), ("Dummy Data", 2, 3)]


def test_a_repeat_of_an_earlier_runs_file_has_no_twin():
    # sj2's file came in an earlier run: nothing read this run shares the header.
    ignored, _ = game_ignored.find(TRANSCRIPT, handed()[:2], "B")
    assert [(i.packet.filename, i.duplicate_of) for i in ignored] == [("013B0201.001", None)]


def test_two_files_it_cannot_tell_apart_mark_nothing():
    # Both of node 2's files are fully listed: say so, and guess nothing.
    twin = (row("013B0201.006"), packet(SAME, [(RECON, 2, 1, b"q2" * 22)]))
    ignored, unaccounted = game_ignored.find(TRANSCRIPT, [handed()[0], twin, handed()[2]], "B")
    assert ignored == [] and unaccounted == {2}


def test_a_file_it_cannot_parse_is_never_marked():
    ignored, unaccounted = game_ignored.find(
        TRANSCRIPT, [handed()[0], (row("013B0201.001"), b"short"), handed()[2]], "B")
    assert ignored == [] and unaccounted == {2}


def test_marks_are_kept_on_the_packet():
    ignored, _ = game_ignored.find(TRANSCRIPT, handed(), "B")
    game_ignored.mark(ignored, 9237)
    p = ignored[0].packet
    assert p.game_ignored_run_id == 9237 and p.game_duplicate_of == "013B0301.001"
    assert game_ignored.records_of(p)[1]["type"] == "Routing List"
    p.game_ignored_records = "not json"
    assert game_ignored.records_of(p) == []


# ── the run ───────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_a_run_marks_what_its_game_ignored(tmp_path, monkeypatch):
    from backend.services.games import game_for_letter
    from backend.services.league_games import GameInstall
    from backend.services.processing_service import ProcessingService
    import backend.services.providers.sr_games as sr_games

    data = tmp_path / "data"
    for sub in ("packets/inbound", "packets/outbound", "packets/processed"):
        (data / sub).mkdir(parents=True)
    game = data / "dosemu" / "013" / "bre"
    install = GameInstall(league_db_id=1, full_id="013B", game=game_for_letter("B"),
                          folder=game, state="ready", enabled=True,
                          inbound=game / "inbound", outbound=game / "outbound",
                          timeout=60, dos_path="C:\\B013")
    monkeypatch.setattr(sr_games, "league_game", lambda config, league: install)
    packets = []
    for p, content in handed():
        (data / "packets" / "inbound" / p.filename).write_bytes(content)
        p.checksum = p.checksum or hashlib.sha256(content).hexdigest()
        p.dest_bbs_index = HUB
        packets.append(p)

    async def bre(_install):
        for f in (game / "inbound").iterdir():      # the game consumes each file
            f.unlink()
        return {"status": "success", "output": TRANSCRIPT}

    league = MagicMock(id=1, league_id="013", game_type="B", full_id="013B")
    service = ProcessingService(MagicMock(), {"hub": {"bbs_index": "01"},
                                              "server": {"data_dir": str(data)}})
    service.dosemu_runner = MagicMock(run_game_process=bre)
    service.ingest_processing_files = AsyncMock()
    service.collect_outbound_packets = AsyncMock()
    result = await sr_games.SRGamesProvider().process_league(service, league, packets, 77)

    assert result["status"] == "success"
    assert {p.filename: p.game_ignored_run_id for p in packets} == {
        "013B0201.005": None, "013B0201.001": 77, "013B0301.001": None}


@pytest.mark.asyncio
async def test_a_file_the_game_never_took_is_not_called_ignored(tmp_path, monkeypatch):
    """Left in inbound means unconsumed (a BBS.CFG fault), reported apart."""
    from backend.services.games import game_for_letter
    from backend.services.league_games import GameInstall
    from backend.services.processing_service import ProcessingService
    import backend.services.providers.sr_games as sr_games

    data = tmp_path / "data"
    for sub in ("packets/inbound", "packets/outbound", "packets/processed"):
        (data / sub).mkdir(parents=True)
    game = data / "dosemu" / "013" / "bre"
    install = GameInstall(league_db_id=1, full_id="013B", game=game_for_letter("B"),
                          folder=game, state="ready", enabled=True,
                          inbound=game / "inbound", outbound=game / "outbound",
                          timeout=60, dos_path="C:\\B013")
    monkeypatch.setattr(sr_games, "league_game", lambda config, league: install)
    packets = []
    for p, content in handed():
        (data / "packets" / "inbound" / p.filename).write_bytes(content)
        p.checksum = p.checksum or hashlib.sha256(content).hexdigest()
        p.dest_bbs_index = HUB
        packets.append(p)

    async def bre(_install):     # consumes nothing
        return {"status": "success", "output": TRANSCRIPT}

    league = MagicMock(id=1, league_id="013", game_type="B", full_id="013B")
    service = ProcessingService(MagicMock(), {"hub": {"bbs_index": "01"},
                                              "server": {"data_dir": str(data)}})
    service.dosemu_runner = MagicMock(run_game_process=bre)
    service.ingest_processing_files = AsyncMock()
    service.collect_outbound_packets = AsyncMock()
    await sr_games.SRGamesProvider().process_league(service, league, packets, 77)
    assert all(p.game_ignored_run_id is None for p in packets)


# ── Member Status ─────────────────────────────────────────────────────────

def _ignored_from_alpha(w, age=dt.timedelta(minutes=5), twin="555B0301.001", board="02",
                        uploaded_age=None, uploader=None):
    uploader = uploader or {"02": w.alpha, "03": w.bravo}[board]
    p = Packet(filename=f"555B{board}01.001", league_id=w.bre.id, source_bbs_index=board,
               source_client_id=uploader.id,
               dest_bbs_index="01", sequence_number=1, file_size=1,
               uploaded_at=utcnow() - (uploaded_age or age), processed_at=utcnow() - age,
               game_ignored_run_id=9237, game_duplicate_of=twin,
               game_ignored_records=json.dumps([
                   {"type": "Recon Update", "src": 2, "dst": 1, "size": 1448},
                   {"type": "Routing List", "src": 2, "dst": 1, "size": 257}]))
    w.db.add(p)
    w.db.commit()


def test_member_status_names_the_ignored_packet_and_the_missing_routes(world):
    w = world
    from tests.test_league_status import _poll
    _poll(w, w.bre.id)
    _listings(w, bbsinfo([(1, "Nova Hub", utcnow(), "v0.988"), (2, "Alpha", utcnow(), "v0.988"),
                          (3, "Bravo", utcnow(), "v0.988")]), routes(missing=(2,)))
    _ignored_from_alpha(w)
    s = _status(w)
    assert s.state == "packet_ignored"
    assert s.state_detail.startswith(
        "555B0201.001 (Recon Update, Routing List) was ignored as a duplicate of 555B0301.001")
    assert s.state_detail.endswith("; routing information missing")
    assert [i.run_id for i in s.game.ignored] == [9237]


def test_without_a_twin_it_says_an_earlier_file(world):
    w = world
    from tests.test_league_status import _poll
    _poll(w, w.bre.id)
    _healthy_game(w)
    _ignored_from_alpha(w, twin=None)
    assert "duplicate of a file it had already read" in _status(w).state_detail


def test_an_ignore_older_than_the_window_is_not_shown(world):
    w = world
    from tests.test_league_status import _poll
    _poll(w, w.bre.id)
    _healthy_game(w)
    _ignored_from_alpha(w, age=game_status.IGNORED_WINDOW + dt.timedelta(hours=1))
    s = _status(w)
    assert s.state == "ok" and s.game.ignored == []


def test_the_league_page_lists_what_the_ignored_packet_held(world):
    w = world
    _healthy_game(w)
    _ignored_from_alpha(w)
    rows = w.http.get(f"/management/api/v1/leagues/{w.bre.id}/member-status").json()["rows"]
    alpha = next(r for r in rows if r["bbs_name"] == "Alpha")
    assert alpha["game"]["ignored"][0]["filename"] == "555B0201.001"
    record = alpha["game"]["ignored"][0]["records"][1]
    assert {k: v for k, v in record.items() if v is not None} == {
        "type": "Routing List", "src": 2, "dst": 1, "size": 257}


# ── Movements ─────────────────────────────────────────────────────────────

def test_an_attack_in_an_ignored_packet_stops_at_the_hub(db, league):
    p = store(db, league, "attacks_901b0201.001", "901b0201.001", at=t("02:53"), taken=t("02:55"))
    p.game_ignored_run_id = 1
    db.commit()
    journeys = attack_trace.journeys(db, HUB)
    assert {j.stage for j in journeys} == {"attack ignored by the hub game"}
    assert all(h.ignored and h.taken is None for j in journeys for h in j.hops)


def test_traffic_in_an_ignored_packet_stops_at_the_hub(db, league):
    p = store(db, league, "jets_901b0201.015", "901b0201.015", at=t("11:00", day=1, month=10),
              taken=t("11:01", day=1, month=10))
    found = traffic_trace.journeys(traffic_trace.events(db, HUB, league_id=league.id))
    assert {j.stage for j in found} == {"awaiting result", "delivered"}
    p.game_ignored_run_id = 1
    db.commit()
    found = traffic_trace.journeys(traffic_trace.events(db, HUB, league_id=league.id))
    assert {j.stage for j in found} == {"ignored by the hub game"}


# ── review round 1 ────────────────────────────────────────────────────────

def test_a_sysop_sees_nothing_of_another_boards_ignored_packets(world):
    """F1: which packets were ignored and what they held is packet-level."""
    w = world
    _healthy_game(w)
    _ignored_from_alpha(w, board="03", twin="555B0201.009")
    w.act_as("alice")
    body = w.http.get(f"/management/api/v1/leagues/{w.bre.id}/member-status").text
    rows = {r["bbs_name"]: r for r in json.loads(body)["rows"]}
    assert rows["Bravo"]["restricted"] is True
    assert rows["Bravo"]["game"]["ignored"] == []
    assert rows["Bravo"]["state"] != "packet_ignored"
    assert "555B0301.001" not in body and "555B0201.009" not in body and "Routing List" not in body
    w.act_as("admin")
    rows = {r["bbs_name"]: r for r in w.http.get(
        f"/management/api/v1/leagues/{w.bre.id}/member-status").json()["rows"]}
    assert rows["Bravo"]["game"]["ignored"][0]["filename"] == "555B0301.001"


def test_a_repaint_that_cut_a_line_from_a_read_file_marks_nothing():
    """F2: two files missing a line, one duplicate: don't guess which."""
    cut = TRANSCRIPT.replace(line("Player List", 2, 1, 21), "")
    ignored, unaccounted = game_ignored.find(cut, handed(), "B")
    assert ignored == [] and unaccounted == {2}


def test_records_of_the_same_size_are_told_apart_by_type():
    """F3: a 2-byte Recon Request is not the 2-byte Dummy Data the game read."""
    REQUEST = 0x01
    assert bre_packet.RECORD_TYPES[REQUEST] == "Recon Request"
    read = packet(OTHER, [(RECON, 2, 1, b"q2" * 22), (DUMMY, 2, 3, b"dd")])
    lost = packet(SAME, [(RECON, 2, 1, b"q2" * 22), (REQUEST, 2, 3, b"dd")])
    transcript = "\n".join(["Processing Incoming Data from Node 2",
                            line("Recon Update", 2, 1, 44), line("Dummy Data", 2, 3, 2),
                            "Processing Incoming Data from Node 2", "Duplicate File - Ignoring"])
    ignored, _ = game_ignored.find(transcript, [(row("013B0201.004"), read),
                                                (row("013B0201.005"), lost)], "B")
    assert [i.packet.filename for i in ignored] == ["013B0201.005"]


async def _run(tmp_path, monkeypatch, packets_and_files, consume=True, collect=None):
    from backend.services.games import game_for_letter
    from backend.services.league_games import GameInstall
    from backend.services.processing_service import ProcessingService
    import backend.services.providers.sr_games as sr_games

    data = tmp_path / "data"
    for sub in ("packets/inbound", "packets/outbound", "packets/processed"):
        (data / sub).mkdir(parents=True, exist_ok=True)
    game = data / "dosemu" / "013" / "bre"
    install = GameInstall(league_db_id=1, full_id="013B", game=game_for_letter("B"),
                          folder=game, state="ready", enabled=True,
                          inbound=game / "inbound", outbound=game / "outbound",
                          timeout=60, dos_path="C:\\B013")
    monkeypatch.setattr(sr_games, "league_game", lambda config, league: install)
    for p, content in packets_and_files:
        if content is not None:
            (data / "packets" / "inbound" / p.filename).write_bytes(content)
            p.checksum = p.checksum or hashlib.sha256(content).hexdigest()
        p.dest_bbs_index = HUB

    async def bre(_install):
        if consume:
            for f in (game / "inbound").iterdir():
                f.unlink()
        return {"status": "success", "output": TRANSCRIPT}

    league = MagicMock(id=1, league_id="013", game_type="B", full_id="013B")
    db = MagicMock()
    service = ProcessingService(db, {"hub": {"bbs_index": "01"},
                                     "server": {"data_dir": str(data)}})
    service.dosemu_runner = MagicMock(run_game_process=bre)
    service.ingest_processing_files = AsyncMock()
    service.collect_outbound_packets = collect or AsyncMock()
    result = await sr_games.SRGamesProvider().process_league(
        service, league, [p for p, _ in packets_and_files], 77)
    return result, db


@pytest.mark.asyncio
async def test_two_uploads_under_one_name_mark_only_the_one_the_game_had(tmp_path, monkeypatch):
    """F4: the inbound file is the second upload; the first row isn't it."""
    import hashlib
    older, newer = row("013B0201.001"), row("013B0201.001")
    older.id, newer.id = 1, 2
    older.checksum = hashlib.sha256(b"an earlier upload").hexdigest()
    newer.checksum = hashlib.sha256(SJ1_FIRST).hexdigest()
    rest = [(row("013B0201.005"), SJ1_OLD), (row("013B0301.001"), SJ2_FIRST)]
    await _run(tmp_path, monkeypatch, [(older, None), (newer, SJ1_FIRST)] + rest)
    assert older.game_ignored_run_id is None and newer.game_ignored_run_id == 77


@pytest.mark.asyncio
async def test_the_mark_is_committed_with_processed_at(tmp_path, monkeypatch):
    """F5: a failure after step 3 can't lose the mark."""
    seen = {}

    async def broken(*_a):
        raise RuntimeError("outbound collection failed")

    packets = handed()
    result, db = await _run(tmp_path, monkeypatch, packets, collect=broken)
    assert result["status"] == "error"
    assert db.commit.called
    assert packets[1][0].game_ignored_run_id == 77


def test_an_ignored_replay_does_not_undo_an_accepted_copy(db, league):
    """F6: the same attack accepted once, then replayed and thrown away."""
    store(db, league, "attacks_901b0201.001", "901b0201.001", at=t("02:53"), taken=t("02:55"))
    replay = store(db, league, "attacks_901b0201.001", "901b0201.002", at=t("03:53"),
                   taken=t("03:55"))
    replay.game_ignored_run_id = 1
    db.commit()
    journeys = attack_trace.journeys(db, HUB)
    assert not any(j.attack_ignored for j in journeys)
    assert "attack ignored by the hub game" not in {j.stage for j in journeys}


def test_an_ignored_leg_is_not_called_a_lost_relay(db, league):
    """F7: no relay because the game threw the attack away, not because the
    hub no longer holds it."""
    old = utcnow() - attack_trace.RELAY_WINDOW - dt.timedelta(hours=1)
    def journey(ignored):
        return attack_trace.Journey(attack_id="x", league_id=league.id, from_planet=2,
                                    to_planet=3, attacker="A", target="B", attack_type=None,
                                    launched=None, resolved=None, attack_at_hub=old,
                                    attack_ignored=ignored)
    lost, plain = journey(True), journey(False)
    attack_trace._unheld(db, [lost, plain], 1)
    assert plain.unheld_relay_to == 3           # the heuristic still works
    assert lost.unheld_relay_to is None and lost.stage == "attack ignored by the hub game"


def test_an_ignored_send_takes_no_result():
    """F8: two sends on one chain, the second thrown away: the result is the first's."""
    def event(key, role, ignored=False, at=0):
        e = traffic_trace.Event(key=key, league_id=1, record_type=1, kind="Bombing Op",
                                from_planet=2, to_planet=3, chain="c", role=role,
                                at_hub=t("01:00") + dt.timedelta(minutes=at))
        e.ignored = ignored
        return e
    first = event("a", bre_packet.SEND, at=0)
    second = event("b", bre_packet.SEND, ignored=True, at=1)
    result = event("r", bre_packet.RESULT, at=2)
    js = traffic_trace._pairs([first, second, result])
    by_key = {j.events[0].key: j for j in js}
    assert [e.key for e in by_key["a"].events] == ["a", "r"]
    assert by_key["b"].stage == "ignored by the hub game"


def test_the_window_runs_from_the_ignore_not_the_upload(world):
    """F9: a packet that waited days for its game, then was ignored today."""
    w = world
    from tests.test_league_status import _poll
    _poll(w, w.bre.id)
    _healthy_game(w)
    _ignored_from_alpha(w, uploaded_age=game_status.IGNORED_WINDOW + dt.timedelta(days=1))
    assert _status(w).state == "packet_ignored"


# ── review round 2 ────────────────────────────────────────────────────────

def test_a_lone_leftover_that_supplied_a_listed_record_is_not_marked():
    """F11: .006 holds only records .005 also has; a repaint cut .005's Player
    List. .005 is then the only leftover, but its Dummy Data is in the
    transcript and only it could have given that, so the game read it."""
    cut = TRANSCRIPT.replace(line("Player List", 2, 1, 21), "")
    subset = (row("013B0201.006"), packet(SAME, [(RECON, 2, 1, b"q2" * 22)]))
    ignored, unaccounted = game_ignored.find(cut, [handed()[0], subset, handed()[2]], "B")
    assert ignored == [] and unaccounted == {2}


def test_an_ignore_shows_even_before_the_league_has_a_listing(world):
    """F12: the run marked a packet but stored no BBSINFO or ROUTEINFO."""
    w = world
    from tests.test_league_status import _poll
    _poll(w, w.bre.id)
    _ignored_from_alpha(w)
    s = _status(w)
    assert s.state == "packet_ignored" and s.game.ignored[0].filename == "555B0201.001"
    _ignored_from_alpha(w, board="03", twin=None)
    w.act_as("alice")
    rows = {r["bbs_name"]: r for r in w.http.get(
        f"/management/api/v1/leagues/{w.bre.id}/member-status").json()["rows"]}
    assert rows["Bravo"]["restricted"] is True and rows["Bravo"]["game"] is None


def _mark(db, filename):
    p = db.query(Packet).filter(Packet.filename == filename).one()
    p.game_ignored_run_id = 1
    db.commit()


def _gooie_via_hub(db, league, killed=True, results=True):
    """Planet 2 funds a Gooie on planet 3: every record goes through the hub,
    in packets addressed to it, which its game could ignore. A Gooie record
    is [target planet][sending planet]."""
    from tests.test_traffic import news, store_built
    store_built(db, league, "901B0201.101", [
        news(2, 3, "10/01/2026 00:25:00 - Gooie Kablooie funding completed on Raider Two."),
        news(2, 3, "10/02/2026 11:45:10 - Gooie Kablooie arrives from Raider Two in approximately 53 Hours."),
    ], t("01:00", day=2, month=10), t("01:05", day=2, month=10))
    store_built(db, league, "901B0201.102", [
        (bre_packet.GOOIE_ATTACK, 2, 3, bytes([3, 2, 0x64, 5]) + bytes(range(1, 9))),
    ], t("00:30", day=4, month=10), t("00:31", day=4, month=10))
    if results:
        store_built(db, league, "901B0301.103", [
            (bre_packet.GOOIE_RESULTS, 3, 2, bytes([3, 2]) + struct.pack("<i", 7000) + b"\x64"),
        ] + ([news(3, 2, "Gooie Kablooie destroyed on Hub Target")] if killed else []),
            t("14:00", day=4, month=10), t("14:10", day=4, month=10))


def test_an_ignored_gooie_attack_is_not_launched(db, league):
    """F13: the Gooie reached the hub only in a packet its game threw away."""
    from tests.test_traffic import by_kind, journeys
    _gooie_via_hub(db, league, results=False)
    gooie, = by_kind(journeys(db), "Gooie Kablooie")
    assert gooie.stage == "launched"
    _mark(db, "901B0201.102")
    gooie, = by_kind(journeys(db), "Gooie Kablooie")
    assert gooie.stage == "ignored by the hub game"


def test_an_ignored_kill_notice_does_not_close_the_gooie(db, league):
    """F13: a Gooie Destroyed notice the hub's game threw away is no kill."""
    from tests.test_traffic import by_kind, journeys
    _gooie_via_hub(db, league, killed=True)
    assert {j.stage for j in by_kind(journeys(db), "Gooie Kablooie")} == {"destroyed"}
    _mark(db, "901B0301.103")
    stages = [j.stage for j in by_kind(journeys(db), "Gooie Kablooie")]
    assert "destroyed" not in stages and len(stages) == 1


# ── review round 3 ────────────────────────────────────────────────────────

def test_an_owner_sees_their_packet_and_its_twin(world):
    """F14, as lime ruled: the twin is another board's packet, but BRE and FE
    filenames aren't private, and the twin says which board collided."""
    w = world
    from tests.test_league_status import _poll
    _poll(w, w.bre.id)
    _healthy_game(w)
    _ignored_from_alpha(w)
    w.act_as("alice")
    for url in (f"/management/api/v1/leagues/{w.bre.id}/member-status",
                f"/management/api/v1/clients/{w.alpha.id}/league-status"):
        alpha = next(r for r in w.http.get(url).json()["rows"]
                     if r["bbs_name"] == "Alpha" and r["full_id"] == "555B")
        assert alpha["game"]["ignored"][0]["duplicate_of"] == "555B0301.001", url
        assert "duplicate of 555B0301.001" in alpha["state_detail"]


@pytest.mark.parametrize("order", [(0, 1, 2), (1, 0, 2), (2, 1, 0)])
def test_a_header_shared_by_several_read_files_names_no_twin(order):
    """F15: .006 and .005 both look read and share .001's header; either may
    have been skipped, so neither is named."""
    same_recon = (RECON, 2, 1, b"q2" * 22)
    files = [(row("013B0201.006"), packet(SAME, [same_recon])),
             (row("013B0201.005"), packet(SAME, [same_recon, (PLAYERS, 2, 1, b"p" * 21)])),
             (row("013B0201.001"), packet(SAME, [same_recon, (ROUTING, 2, 1, b"y" * 31)]))]
    transcript = "\n".join(["Processing Incoming Data from Node 2",
                            line("Recon Update", 2, 1, 44), line("Player List", 2, 1, 21),
                            "Processing Incoming Data from Node 2", "Duplicate File - Ignoring"])
    ignored, _ = game_ignored.find(transcript, [files[i] for i in order], "B")
    assert [(i.packet.filename, i.duplicate_of) for i in ignored] == [("013B0201.001", None)]


def test_a_node_passed_to_another_board_does_not_show_the_one_befores_ignores(world):
    """#408 F1, for BRE too: Bravo uploaded it from node 02, which Alpha holds now."""
    w = world
    from tests.test_league_status import _poll
    _poll(w, w.bre.id)
    _healthy_game(w)
    _ignored_from_alpha(w, uploader=w.bravo)
    assert _status(w).game.ignored == []
