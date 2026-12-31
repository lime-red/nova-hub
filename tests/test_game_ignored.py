"""Packets the hub's own BRE or FE threw away as duplicates (#402).

On dev on 31 Dec 2026, sj1 and sj2 (one nova-client daemon) wrote their first
packets after a reset in the same second, so with the same 12-byte header. The
hub's BRE read sj2's and logged "Duplicate File - Ignoring" for sj1's, the only
one with its Routing List. These tests rebuild that with made-up packets: the
real ones carry board names and players' messages.
"""
import datetime as dt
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

def _ignored_from_alpha(w, age=dt.timedelta(minutes=5), twin="555B0301.001"):
    p = Packet(filename="555B0201.001", league_id=w.bre.id, source_bbs_index="02",
               dest_bbs_index="01", sequence_number=1, file_size=1,
               uploaded_at=utcnow() - age, processed_at=utcnow() - age,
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
    assert alpha["game"]["ignored"][0]["records"][1] == {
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
