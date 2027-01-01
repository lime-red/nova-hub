"""Immortal Barons through the hub (#100): fan-out, collisions, the native run,
the roster, and what the SR-game machinery must leave alone.

The hub's game is a shell script standing in for immortal-barons: it "applies"
every *.brp in its inbound (records the name and deletes it, as the game does)
and publishes whatever the test left in to_send/ into its outbound.
"""

import asyncio
import os
import stat
import sys
import tomllib
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

sys.path.insert(0, str(Path(__file__).parent.parent))

from main import app, management_app, service_app
from backend.core.config import get_config
from backend.core.database import get_db
from backend.core.security import create_service_token, get_current_user, require_admin
from backend.models.database import Base, Client, League, LeagueMembership, Packet, SysopUser
from backend.services import processing_service
from backend.services.claim_links import LeagueEntry, render_config_psd1, render_config_toml
from backend.services.processing_service import ProcessingService
from backend.services.providers import provider_for
from backend.services.providers.immortal_barons import ImmortalBaronsProvider, valid_board_key
from backend.services.retention_service import RetentionService
from backend.services.sequence_validator import SequenceValidator

KEY_C = "4e1b9c07a3f25d81c6b40e9fa27d3358e1c0b7429dd6a85f3b1e64c0927af8d3"
KEY_HUB = "a" * 64
KEY_COORD = "c0" * 32
IB = provider_for("I")

FAKE_GAME = """#!/bin/sh
# immortal-barons -maint -data DIR
DATA="$3"
for f in "$DATA"/inbound/*; do
  case "$f" in *.brp|*.BRP) basename "$f" >> "$DATA/applied.txt"; rm "$f";; esac
done
for f in "$DATA"/to_send/*; do
  [ -f "$f" ] && mv "$f" "$DATA/outbound/"
done
echo "planetary run done"
[ -f "$DATA/exit_code" ] && exit "$(cat "$DATA/exit_code")"
exit 0
"""


def ib_name(src: int, seq: int, dst: int, league: str = "555") -> str:
    """The game's own name for a packet: L<league>-<src>-<seq, 13 digits>-<dst>.brp, base 36."""
    def b36(n: int) -> str:
        digits = "0123456789abcdefghijklmnopqrstuvwxyz"
        out = ""
        while True:
            n, r = divmod(n, 36)
            out = digits[r] + out
            if n == 0:
                return out
    return f"L{league}-{b36(src)}-{b36(seq).rjust(13, '0')}-{b36(dst)}.brp"


from tests.conftest import install_game


@pytest.fixture
def hub(tmp_path, monkeypatch):
    """A hub with league 555I: node 1 is the hub, members 2 (A), 3 (B) and 4 (C)."""
    engine = create_engine(f"sqlite:///{tmp_path / 'hub.db'}",
                           connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    Session = sessionmaker(bind=engine)
    db = Session()

    admin = SysopUser(username="admin", hashed_password="x", is_superuser=True)
    league = League(league_id="555", game_type="I", name="IB 555", is_active=True,
                    hub_fidonet_address="21:1/100")
    db.add_all([admin, league])
    db.flush()
    boards = {}
    for index, label in ((2, "A"), (3, "B"), (4, "C")):
        client = Client(client_id=f"board_{label}", client_secret="x", bbs_name=f"Board {label}",
                        is_active=True)
        db.add(client)
        db.flush()
        db.add(LeagueMembership(client_id=client.id, league_id=league.id, bbs_index=index,
                                is_active=True, board_key=KEY_C if label == "C" else None))
        boards[label] = client
    db.commit()

    script = tmp_path / "immortal-barons"
    script.write_text(FAKE_GAME)
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    data = tmp_path / "data"

    config = {
        "hub": {"bbs_index": "01", "bbs_name": "Nova Hub", "city": "Austin"},
        "server": {"data_dir": str(data)},
        "dosemu": {"dosemu_path": "/usr/bin/dosemu", "timeout": 60},
    }
    game = install_game(db, config, league, tmp_path / "drive_c", binary=script,
                        hub_board_key=KEY_HUB)
    (game / "to_send").mkdir()
    # What -gen-coord-key leaves beside coord.key: the public half, and a newline
    (game / "coord.pub").write_text(KEY_COORD + "\n")

    def override_get_db():
        s = Session()
        try:
            yield s
        finally:
            s.close()

    saved = {a: dict(a.dependency_overrides) for a in (app, management_app, service_app)}
    for a in (app, management_app, service_app):
        a.dependency_overrides[get_db] = override_get_db
        a.dependency_overrides[get_current_user] = lambda: Session().get(SysopUser, admin.id)
        a.dependency_overrides[require_admin] = lambda: Session().get(SysopUser, admin.id)

    real = get_config()
    saved_raw = {k: real._raw.get(k) for k in ("server", "hub", "games")}
    real._raw["server"] = dict(real._raw.get("server") or {}, data_dir=str(data))
    real._raw["hub"] = dict(real._raw.get("hub") or {}, bbs_index="01")
    real._raw["games"] = config["games"]
    monkeypatch.setattr(processing_service, "trigger_processing", lambda: None)

    yield {
        "http": TestClient(app, base_url="https://testserver"),
        "db": db, "Session": Session, "league": league, "boards": boards,
        "config": config, "game": game, "data": data,
    }

    db.close()
    engine.dispose()
    for k, v in saved_raw.items():
        if v is None:
            real._raw.pop(k, None)
        else:
            real._raw[k] = v
    for a, overrides in saved.items():
        a.dependency_overrides.clear()
        a.dependency_overrides.update(overrides)


def upload(hub, board: str, filename: str, body: bytes):
    token = create_service_token(hub["boards"][board].client_id)
    return hub["http"].put(f"/service/api/v1/leagues/555I/packets/{filename}", content=body,
                           headers={"Authorization": f"Bearer {token}"})


def download(hub, board: str, filename: str):
    token = create_service_token(hub["boards"][board].client_id)
    return hub["http"].get(f"/service/api/v1/leagues/555I/packets/{filename}",
                           headers={"Authorization": f"Bearer {token}"})


def listed(hub, board: str) -> set[str]:
    token = create_service_token(hub["boards"][board].client_id)
    r = hub["http"].get("/service/api/v1/leagues/555I/packets",
                        headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 200, r.text
    return {p["filename"] for p in r.json()["packets"]}


def dests(hub, filename: str) -> list[str]:
    db = hub["Session"]()
    try:
        return sorted(p.dest_bbs_index for p in
                      db.query(Packet).filter(Packet.filename == filename.upper()).all())
    finally:
        db.close()


def run_batch(hub):
    """One processing batch; the run's (status, error_message)."""
    db = hub["Session"]()
    try:
        run = asyncio.run(ProcessingService(db, hub["config"]).process_batch())
        return run.status, run.error_message
    finally:
        db.close()


# -- routing ------------------------------------------------------------------

def test_a_broadcast_is_a_row_for_the_hub_and_every_member_but_its_sender(hub):
    broadcast = ib_name(2, 1, 0)
    assert upload(hub, "A", broadcast, b'{"Seq": 1}').status_code == 200
    assert dests(hub, broadcast) == ["01", "03", "04"]


def test_a_packet_for_one_board_is_one_row(hub):
    direct = ib_name(2, 2, 3)
    assert upload(hub, "A", direct, b'{"Seq": 2}').status_code == 200
    assert dests(hub, direct) == ["03"]


def test_the_same_bytes_again_are_the_same_packet(hub):
    broadcast = ib_name(2, 1, 0)
    first = upload(hub, "A", broadcast, b'{"Seq": 1}').json()
    second = upload(hub, "A", broadcast, b'{"Seq": 1}').json()
    assert first["packet_id"] == second["packet_id"]
    assert dests(hub, broadcast) == ["01", "03", "04"]


def test_different_bytes_under_a_known_name_are_refused_not_replaced(hub):
    direct = ib_name(2, 2, 3)
    assert upload(hub, "A", direct, b'{"Seq": 2}').status_code == 200
    r = upload(hub, "A", direct, b'{"Seq": 2, "forged": true}')
    assert r.status_code == 409
    assert (hub["data"] / "packets" / "inbound" / direct.upper()).read_bytes() == b'{"Seq": 2}'


def test_a_name_without_a_node_number_is_refused(hub):
    # A board with no roster yet names its packets by digest; the hub cannot route them.
    assert upload(hub, "A", "L555-ABCDEFGHIJKLMNOPQRSTUVWXYZ.brp", b"{}").status_code == 400


# -- one batch ----------------------------------------------------------------

def test_a_batch_gives_the_hub_its_own_mail_and_the_members_theirs(hub):
    broadcast, direct = ib_name(2, 1, 0), ib_name(2, 2, 3)
    upload(hub, "A", broadcast, b'{"Seq": 1}')
    upload(hub, "A", direct, b'{"Seq": 2}')
    # What the hub's game sends back this run: a broadcast of its own
    (hub["game"] / "to_send" / ib_name(1, 5, 0)).write_bytes(b'{"Seq": 5}')

    status, error = run_batch(hub)
    assert status == "completed", error

    # The hub's game was handed the broadcast, and not the mail between A and B.
    assert (hub["game"] / "applied.txt").read_text().split() == [broadcast.upper()]
    # Everything that left the hub is in its outbound, and the uploads are archived.
    outbound = hub["data"] / "packets" / "outbound"
    assert {broadcast.upper(), direct.upper(), ib_name(1, 5, 0).upper()} <= {
        p.name for p in outbound.iterdir()}
    assert not any((hub["data"] / "packets" / "inbound").iterdir())
    assert (hub["data"] / "packets" / "processed" / direct.upper()).is_file()

    # The hub's broadcast went to every member.
    assert dests(hub, ib_name(1, 5, 0)) == ["02", "03", "04"]

    # Each board sees, and can fetch, exactly its own.
    assert {broadcast.upper(), direct.upper(), ib_name(1, 5, 0).upper()} <= listed(hub, "B")
    assert download(hub, "B", broadcast.upper()).content == b'{"Seq": 1}'
    assert download(hub, "C", broadcast.upper()).status_code == 200
    assert download(hub, "B", direct.upper()).status_code == 200
    assert download(hub, "C", direct.upper()).status_code == 403
    assert download(hub, "A", broadcast.upper()).status_code == 403  # its own
    assert download(hub, "A", ib_name(1, 5, 0).upper()).status_code == 200


def test_a_run_records_the_league_it_worked_on(hub):
    # Retention deletes the packets and file rows a run's league used to be
    # read from, long before the run, so the run records it (#223).
    from backend.models.database import ProcessingRun, ProcessingRunLeague

    upload(hub, "A", ib_name(2, 1, 0), b'{"Seq": 1}')
    assert run_batch(hub)[0] == "completed"
    db = hub["Session"]()
    try:
        run = db.query(ProcessingRun).order_by(ProcessingRun.id.desc()).first()
        assert [(r.processing_run_id, r.league_id) for r in db.query(ProcessingRunLeague)] == [
            (run.id, hub["league"].id)]
    finally:
        db.close()


def test_a_run_that_meets_a_new_fault_still_delivers_and_says_it_failed(hub):
    # The game exits 1 for a transport fault it has not reported before, after
    # applying the rest and writing its outbox.
    upload(hub, "A", ib_name(2, 1, 0), b'{"Seq": 1}')
    (hub["game"] / "to_send" / ib_name(1, 6, 2)).write_bytes(b'{"Seq": 6}')
    (hub["game"] / "exit_code").write_text("1")

    status, error = run_batch(hub)
    assert status == "failed"
    assert "exited 1" in error
    assert dests(hub, ib_name(1, 6, 2)) == ["02"]
    db = hub["Session"]()
    try:
        assert all(p.processed_at for p in db.query(Packet).filter(
            Packet.filename == ib_name(2, 1, 0).upper()))
    finally:
        db.close()


def test_the_hubs_game_never_overwrites_a_different_packet(hub):
    name = ib_name(1, 7, 3).upper()
    outbound = hub["data"] / "packets" / "outbound"
    outbound.mkdir(parents=True)
    (outbound / name).write_bytes(b"the first")
    (hub["game"] / "to_send" / ib_name(1, 7, 3)).write_bytes(b"something else")

    run_batch_with_nothing = asyncio.run(
        IB.collect_outbound(ProcessingService(hub["db"], hub["config"]), hub["league"], 0,
                            hub["game"] / "to_send"))
    assert run_batch_with_nothing is None
    assert (outbound / name).read_bytes() == b"the first"
    assert (hub["game"] / "to_send" / ib_name(1, 7, 3)).is_file()
    assert dests(hub, name) == []


def test_attacks_are_traced_on_upload_and_as_the_hubs_game_writes_them(hub):
    from backend.models.database import AttackSighting
    attack = (b'{"Date": "2026-10-01", "FromNode": 2, "ToNode": 1, "Attacks": [{"ID": 5, '
              b'"TargetEmpire": "Hubland", "Kind": 1, "Group": false, "FromEmpire": "Two"}]}')
    assert upload(hub, "A", ib_name(2, 1, 1), attack).status_code in (200, 201)
    result = (b'{"Date": "2026-10-01", "FromNode": 1, "ToNode": 2, "Results": [{"ID": 5, '
              b'"TargetEmpire": "Hubland", "Won": false, "Kind": "Normal Attack"}]}')
    (hub["game"] / "to_send" / ib_name(1, 2, 2)).write_bytes(result)
    asyncio.run(IB.collect_outbound(ProcessingService(hub["db"], hub["config"]), hub["league"], 0,
                                    hub["game"] / "to_send"))
    db = hub["Session"]()
    try:
        got = sorted((s.attack_id, s.is_result) for s in db.query(AttackSighting))
    finally:
        db.close()
    assert got == [("0.2.5", False), ("0.2.5", True)]


def test_temp_files_and_renamed_duplicates_are_not_packets(hub):
    out = hub["game"] / "outbound"
    (out / f".{ib_name(1, 8, 2)}-123.tmp").write_bytes(b"half")
    (out / ib_name(1, 9, 2).replace(".brp", ".br1")).write_bytes(b"dupe")
    asyncio.run(IB.collect_outbound(ProcessingService(hub["db"], hub["config"]),
                                    hub["league"], 0, out))
    assert hub["db"].query(Packet).count() == 0


def test_a_league_with_no_hub_game_leaves_its_packets_waiting(hub):
    from backend.models.database import LeagueGame
    hub["db"].query(LeagueGame).delete()
    hub["db"].commit()
    upload(hub, "A", ib_name(2, 1, 0), b'{"Seq": 1}')
    db = hub["Session"]()
    try:
        assert asyncio.run(ProcessingService(db, hub["config"]).process_batch()) is None
        # A broadcast: a row for the hub and each member but the sender, all waiting.
        assert db.query(Packet).filter(Packet.processed_at.is_(None)).count() == 3
    finally:
        db.close()


# -- sequence numbers ------------------------------------------------------------

def test_ib_routes_are_not_examined_for_gaps(hub):
    for seq in (1, 2, 9, 40):  # a sender's counter, spread over destinations
        upload(hub, "A", ib_name(2, seq, 3), f'{{"Seq": {seq}}}'.encode())
    db = hub["Session"]()
    try:
        assert SequenceValidator(db, hub_index="01")._routes() == []
    finally:
        db.close()


# -- the roster ------------------------------------------------------------------

def test_the_roster_is_a_mesh_with_the_hub_as_node_1_and_the_keys_on_line_7(hub):
    content, problems = IB.roster(hub["db"], hub["config"], hub["league"])
    assert problems == []
    entries = [e.split("\r\n") for e in content.strip("\r\n").split("\r\n\r\n")]
    # No HOST lines; a new IB league marks the hub RELAY (#243).
    assert [e[0] for e in entries] == ["1 RELAY", "2", "3", "4"]
    assert entries[0][:3] == ["1 RELAY", "Nova Hub", "21:1/100"]
    assert entries[0][6] == KEY_HUB
    assert entries[1] == ["2", "Board A", "-", "-", "-", "-"]
    assert entries[3][6] == KEY_C
    assert "HOST" not in content


def test_the_roster_can_mark_the_hub_relay(hub):
    """#243: "1 RELAY", a board with no players, and still a mesh (no HOST)."""
    hub["league"].ib_hub_relay = True
    hub["db"].commit()
    content, problems = IB.roster(hub["db"], hub["config"], hub["league"])
    assert problems == []
    entries = [e.split("\r\n") for e in content.strip("\r\n").split("\r\n\r\n")]
    assert [e[0] for e in entries] == ["1 RELAY", "2", "3", "4"]
    assert "HOST" not in content
    # Off, the hub's line is a plain node number.
    hub["league"].ib_hub_relay = False
    hub["db"].commit()
    content, _ = IB.roster(hub["db"], hub["config"], hub["league"])
    assert content.strip("\r\n").split("\r\n")[0] == "1"
    # The hub's own reading of the roster still finds node 1.
    from backend.services import ib_hub_game
    (hub["game"] / "ibnodes.dat").write_text(content)
    assert ib_hub_game.roster(hub["game"])["Nova Hub"] == 1


def test_the_roster_needs_the_hub_at_node_1(hub):
    hub["config"]["hub"]["bbs_index"] = "05"
    content, problems = IB.roster(hub["db"], hub["config"], hub["league"])
    assert content is None
    assert "node 1" in problems[0]


def test_the_roster_goes_into_the_hubs_game_and_out_to_the_members(hub):
    published, problems = IB.generate_nodelist(hub["db"], hub["config"], hub["league"])
    assert problems == []
    assert published.name == "IBNODES.555"
    assert (hub["game"] / "ibnodes.dat").read_bytes() == published.read_bytes()
    assert dests(hub, "IBNODES.555") == ["02", "03", "04"]
    assert download(hub, "B", "IBNODES.555").content == published.read_bytes()

    # Unchanged, it is not queued again.
    db = hub["Session"]()
    try:
        db.query(Packet).filter(Packet.filename == "IBNODES.555").update(
            {"is_downloaded": True})
        db.commit()
    finally:
        db.close()
    IB.generate_nodelist(hub["db"], hub["config"], hub["league"])
    db = hub["Session"]()
    try:
        assert all(p.is_downloaded for p in
                   db.query(Packet).filter(Packet.filename == "IBNODES.555"))
    finally:
        db.close()



def test_an_approval_regenerates_the_ib_roster_not_a_bre_nodelist(hub):
    """Approving an application regenerates the leagues it grants. For an IB
    league that is the roster, as Generate Nodelist writes it: the SR
    generator would write BRE's layout under the IB name, without the keys."""
    from backend.services.applications import regenerate_nodelists

    assert regenerate_nodelists(hub["db"], [hub["league"].id], hub["config"]) == []
    published = hub["game"] / "ibnodes.dat"
    content, _ = IB.roster(hub["db"], hub["config"], hub["league"])
    assert published.read_bytes() == content.encode()
    assert b"HOST" not in published.read_bytes()

def coordinator_key(hub, board: str, league: str = "555I"):
    token = create_service_token(hub["boards"][board].client_id)
    return hub["http"].get(f"/service/api/v1/leagues/{league}/coordinator-key",
                           headers={"Authorization": f"Bearer {token}"})


def test_a_member_gets_the_coordinator_key_from_the_hubs_game(hub):
    r = coordinator_key(hub, "A")
    assert r.status_code == 200, r.text
    assert r.json() == {"league_id": "555I", "public_key": KEY_COORD}


def test_the_coordinator_key_is_for_members_only(hub):
    hub["db"].add(Client(client_id="outsider", client_secret="x", bbs_name="Outsider",
                         is_active=True))
    hub["db"].commit()
    token = create_service_token("outsider")
    r = hub["http"].get("/service/api/v1/leagues/555I/coordinator-key",
                        headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 403
    assert coordinator_key(hub, "A", league="556I").status_code == 404


def test_no_coordinator_key_is_a_404_that_names_no_path(hub):
    (hub["game"] / "coord.pub").unlink()
    r = coordinator_key(hub, "A")
    assert r.status_code == 404
    assert str(hub["game"]) not in r.text
    key, why_not = IB.coordinator_key(hub["config"], hub["league"])
    assert key is None and "-gen-coord-key" in why_not


def test_a_coordinator_key_that_is_not_a_key_is_refused(hub):
    (hub["game"] / "coord.pub").write_text("not a key\n")
    assert coordinator_key(hub, "A").status_code == 404
    assert "64-character" in IB.coordinator_key(hub["config"], hub["league"])[1]


def test_the_sr_games_have_no_coordinator_key(hub):
    bre = League(league_id="555", game_type="B", name="BRE 555")
    key, why_not = provider_for("B").coordinator_key(hub["config"], bre)
    assert key is None and "does not sign" in why_not


def test_nodelist_generation_says_when_there_is_no_coordinator_key(hub):
    (hub["game"] / "coord.pub").unlink()
    published, problems = IB.generate_nodelist(hub["db"], hub["config"], hub["league"])
    assert published is not None
    assert any("-gen-coord-key" in p for p in problems)


def test_the_league_page_shows_the_coordinator_key(hub):
    r = hub["http"].get(f"/management/api/v1/leagues/{hub['league'].id}")
    assert r.status_code == 200, r.text
    assert r.json()["coordinator_key"] == KEY_COORD
    assert r.json()["coordinator_key_problem"] is None


def test_a_board_key_is_64_hex_or_nothing():
    assert valid_board_key(KEY_C.upper()) == KEY_C
    assert valid_board_key("") is None
    assert valid_board_key(None) is None
    with pytest.raises(ValueError):
        valid_board_key("not a key")


def test_an_admin_sets_a_boards_key_and_only_in_an_ib_league(hub):
    db = hub["Session"]()
    try:
        m = db.query(LeagueMembership).filter(LeagueMembership.bbs_index == 2).one()
        league_id, membership_id = m.league_id, m.id
    finally:
        db.close()
    url = f"/management/api/v1/leagues/{league_id}/members/{membership_id}"
    r = hub["http"].patch(url, json={"board_key": "nope"})
    assert r.status_code == 400
    r = hub["http"].patch(url, json={"board_key": KEY_C.upper()})
    assert r.status_code == 200, r.text
    assert r.json()["board_key"] == KEY_C
    r = hub["http"].patch(url, json={"board_key": ""})
    assert r.json()["board_key"] is None

    db = hub["Session"]()
    try:
        bre = League(league_id="556", game_type="B", name="BRE 556")
        db.add(bre)
        db.flush()
        m = LeagueMembership(client_id=hub["boards"]["A"].id, league_id=bre.id, bbs_index=2)
        db.add(m)
        db.commit()
        url = f"/management/api/v1/leagues/{bre.id}/members/{m.id}"
    finally:
        db.close()
    assert hub["http"].patch(url, json={"board_key": KEY_C}).status_code == 400


def test_an_ib_league_has_a_reset_form(hub):
    r = hub["http"].get(f"/management/api/v1/leagues/{hub['league'].id}/reset")
    assert r.status_code == 200 and r.json()["game_type"] == "I"


# -- client config ---------------------------------------------------------------

def test_a_members_config_runs_the_game_natively():
    entry = LeagueEntry("IB", "555", 3, "I")
    client = Client(client_id="board_b", bbs_name="Board B")
    config = tomllib.loads(render_config_toml(client, "s3cret", "https://hub", [entry]))
    league = config["leagues"]["IB"]["555"]
    assert league["runner"] == "native"
    assert league["bbs_index"] == 3
    assert league["maintenance_args"].startswith("-maint -data ")
    assert "dosemu" not in league["game_folder"]

    psd1 = render_config_psd1(client, None, "https://hub", [entry])
    assert "immortal-barons.exe" in psd1 and "PLANETARY" not in psd1


def test_an_sr_entry_without_a_letter_still_finds_its_provider():
    assert LeagueEntry("BRE", "015", 2).provider is provider_for("B")


# -- retention -------------------------------------------------------------------

def _aged(path: Path, data: bytes, days: int):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    old = path.stat().st_mtime - days * 86400
    os.utime(path, (old, old))


def test_retention_prunes_old_ib_packets_but_not_one_still_waiting(hub):
    data = hub["data"]
    processed = data / "packets" / "processed" / ib_name(2, 1, 0).upper()
    delivered = data / "packets" / "outbound" / ib_name(2, 2, 3).upper()
    waiting = data / "packets" / "outbound" / ib_name(2, 3, 4).upper()
    recent = data / "packets" / "processed" / ib_name(2, 4, 0).upper()
    bre = data / "packets" / "processed" / "555B0201.001"
    for path in (processed, delivered, waiting, bre):
        _aged(path, b"x", days=90)
    _aged(recent, b"x", days=1)

    db = hub["Session"]()
    try:
        from backend.core.clock import utcnow
        db.add_all([
            Packet(filename=delivered.name, league_id=hub["league"].id, source_bbs_index="02",
                   dest_bbs_index="03", sequence_number=2, file_size=1,
                   downloaded_at=utcnow()),
            Packet(filename=waiting.name, league_id=hub["league"].id, source_bbs_index="02",
                   dest_bbs_index="04", sequence_number=3, file_size=1,
                   dest_client_id=hub["boards"]["A"].id),   # someone's to collect (#416)
        ])
        db.commit()
        deleted, _ = RetentionService(db, 30, data_dir=data).purge_packet_files()
    finally:
        db.close()

    assert deleted == 2
    assert not processed.exists() and not delivered.exists()
    assert waiting.exists() and recent.exists()
    assert bre.exists()  # a wrapping name bounds itself; never touched


def test_a_members_broadcast_file_goes_once_the_boards_have_it_though_the_hub_never_downloads(hub):
    # A broadcast from board 02 is a row for the hub and one per other board.
    # The hub's game takes its copy from inbound, so the hub's row is never
    # downloaded; counting it as waiting kept every such file for ever (#210).
    data = hub["data"]
    name = ib_name(2, 7, 0).upper()
    path = data / "packets" / "outbound" / name
    _aged(path, b"x", days=90)
    db = hub["Session"]()
    try:
        from backend.core.clock import utcnow
        now = utcnow()
        db.add_all([Packet(filename=name, league_id=hub["league"].id, source_bbs_index="02",
                           dest_bbs_index=dest, sequence_number=7, file_size=1,
                           processed_at=now, downloaded_at=None if dest == "01" else now)
                    for dest in ("01", "03", "04")])
        db.commit()
        deleted, _ = RetentionService(db, 30, data_dir=data).purge_packet_files()
    finally:
        db.close()
    assert deleted == 1 and not path.exists()


def _row(db, league, dest, days, *, downloaded=False, processed=True, source="02", seq=1,
         name=None, owner=None, quarantined=False):
    from datetime import timedelta

    from backend.core.clock import utcnow
    at = utcnow() - timedelta(days=days)
    row = Packet(filename=name or ib_name(int(source, 16), seq, int(dest, 16)).upper(),
                 league_id=league.id, source_bbs_index=source, dest_bbs_index=dest,
                 sequence_number=seq, file_size=1, uploaded_at=at,
                 processed_at=at if processed else None,
                 downloaded_at=at if downloaded else None,
                 dest_client_id=owner, has_error=quarantined)
    db.add(row)
    db.commit()
    return row


def test_delivered_ib_packet_rows_age_out_and_what_is_waiting_or_traced_stays(hub):
    from backend.models.database import TrafficSighting

    db = hub["Session"]()
    try:
        league = hub["league"]
        bre = League(league_id="556", game_type="B", name="BRE 556", is_active=True,
                     hub_fidonet_address="21:1/100")
        db.add(bre)
        db.commit()
        gone = [
            _row(db, league, "03", 20, downloaded=True, seq=1),     # a board took it
            _row(db, league, "01", 20, seq=2),                      # the hub's game took it
        ]
        kept = [
            _row(db, league, "04", 20, seq=3, owner=1),             # still waiting for 04
            _row(db, league, "01", 20, seq=4, processed=False),     # the hub has not run it
            _row(db, league, "03", 5, downloaded=True, seq=5),      # inside the window
            _row(db, league, "03", 20, downloaded=True, seq=6),     # a sighting points at it
            _row(db, bre, "03", 20, downloaded=True, name="556B0203.001"),  # not IB
        ]
        db.add(TrafficSighting(event_key="k", packet_id=kept[3].id, league_id=league.id,
                               record_type=1, kind="Gooie", from_planet=2, to_planet=3))
        db.commit()
        gone_ids, kept_ids = [r.id for r in gone], [r.id for r in kept]

        service = RetentionService(db, 30, batch_size=1)    # batches of one: the cursor walks
        assert service.preview()["packet_rows"] == 2
        assert service.purge()["packet_rows"] == 2
        left = {i for (i,) in db.query(Packet.id)}
        assert not left & set(gone_ids)
        assert set(kept_ids) <= left

        assert RetentionService(db, 30, packet_days=0).purge_packet_rows() == 0
        assert RetentionService(db, 0).purge_packet_rows() == 0     # retention off: all off
    finally:
        db.close()


def test_a_delivery_no_board_can_collect_ages_out_with_its_file(hub):
    """#416 F7: a row quarantined (its holder left), or made with no board to
    collect it, never will be downloaded; retention lets it and its file go,
    while a row still someone's keeps the shared file."""
    data = hub["data"]
    db = hub["Session"]()
    try:
        league = hub["league"]
        quarantined = _row(db, league, "03", 20, seq=7, owner=1, quarantined=True)
        ownerless = _row(db, league, "04", 20, seq=8)
        kept = _row(db, league, "03", 20, seq=9, owner=1)
        for row in (quarantined, ownerless, kept):
            _aged(data / "packets" / "outbound" / row.filename, b"x", days=20)
        ids = (quarantined.id, ownerless.id, kept.id)
        service = RetentionService(db, 30, data_dir=data)
        assert service.purge_packet_rows() == 2
        left = {i for (i,) in db.query(Packet.id)}
        assert ids[0] not in left and ids[1] not in left and ids[2] in left
        deleted, _ = service.purge_packet_files()
        assert deleted == 2
        assert (data / "packets" / "outbound" / kept.filename).exists()
    finally:
        db.close()


def test_packet_retention_reads_its_window_and_the_hubs_board_from_config():
    from backend.services.retention_service import from_config

    raw = {"processing": {"retention_days": 30, "packet_retention_days": 3},
           "hub": {"bbs_index": "1"}}
    service = from_config(None, raw)
    assert (service.packet_days, service.hub) == (3, "01")
    assert from_config(None, {}).packet_days == 14


def test_native_run_logs_age_out_with_dosemus(tmp_path):
    native = tmp_path / "logs" / "native" / "555_ib_20260101_000000.log"
    _aged(native, b"log", days=90)
    deleted, _ = RetentionService(None, 30, data_dir=tmp_path).purge_logs()
    assert deleted == 1 and not native.exists()


def test_the_provider_flags_say_what_the_sr_machinery_skips():
    assert isinstance(IB, ImmortalBaronsProvider)
    assert (IB.checks_sequences, IB.reuses_names, IB.reads_transcripts) == (False, False, False)
    sr = provider_for("B")
    assert (sr.checks_sequences, sr.reuses_names, sr.reads_transcripts) == (True, True, True)
