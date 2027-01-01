"""League Status: each BBS's polls, queue and the hub game's view of it, per league.

The case that asked for it (prod, Oct 2026): eots was in 015F, the hub game
wrote packets for it daily, and eots never listed 015F -- its client had only
015B configured. The game said "No Recons Recieved"; nothing in the console did.

The world here: league 555B, the hub at 01, Alpha at 02 (owned by Alice), Bravo
at 03. IB league 902I, Alpha at 02.
"""
import datetime as dt
import hashlib
import json
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

sys.path.insert(0, str(Path(__file__).parent.parent))

from main import app, management_app, service_app
from backend.services.league_utils import board_clients
from backend.api.service import packets as packets_api
from backend.core import rate_limiter
from backend.core.clock import utcnow
from backend.core.database import get_db
from backend.core.security import get_current_user, get_password_hash
from backend.models.database import (
    Base, Client, ClientLeaguePoll, League, LeagueMembership, Packet, ProcessingRun,
    ProcessingRunFile, SysopUser,
)
from backend.services import game_status

API = "/management/api/v1"
TOKEN_URL = "/service/api/v1/auth/token"
SECRET = "the-secret"
UA = "nova-client-py/0.6.0"


def _local(when: dt.datetime) -> str:
    """A naive UTC time as the game writes it: hub-local, MM/DD/YYYY  HH:MM:SS."""
    return when.replace(tzinfo=dt.timezone.utc).astimezone().strftime("%m/%d/%Y  %H:%M:%S")


def bbsinfo(lines):
    out = ["###  BBS Name                                Last Recon        BRE Version"]
    for index, name, when, version in lines:
        if when is None:
            out.append(f"  {index}) No Recons Recieved")
        else:
            out.append(f"  {index}) {name:<34} {_local(when)}      {version}")
    return "\n".join(out) + "\n"


def routes(missing=(), boards=(1, 2, 3)):
    out = []
    for b in boards:
        out += [f"Routing Paths of BBS # {b:>2}", "-" * 25]
        out.append(f"Information missing for BBS # {b:>2}" if b in missing else f"To BBS #1: {b}->1")
        out.append("")
    return "\n".join(out)


# ── the listings ──────────────────────────────────────────────────────────

def test_bbsinfo_reads_the_lines_production_writes():
    text = ("###  BBS Name                                Last Recon        FE Version\n"
            "  1) Nova Hub                           10/31/2026  00:36:31      v1.06\n"
            "  2) Bobo's Place                       10/30/2026  23:01:02      v1.05\n"
            "  3) No Recons Recieved\n")
    boards = game_status.parse_bbsinfo(text)
    assert boards[1].name == "Nova Hub" and boards[1].version == "v1.06"
    assert boards[1].last_recon == (dt.datetime(2026, 10, 31, 0, 36, 31).astimezone(dt.timezone.utc)
                                    .replace(tzinfo=None))
    assert boards[2].name == "Bobo's Place"
    assert boards[3].last_recon is None and boards[3].version is None


def _utc(*parts) -> dt.datetime:
    return dt.datetime(*parts).astimezone(dt.timezone.utc).replace(tzinfo=None)


def test_bbsinfo_day_zero_is_the_day_before_the_first():
    """Prod, 31 Dec 2026 (#363): BRE and FE both wrote 01/00/2027."""
    text = ("###  BBS Name                                Last Recon        BRE Version\n"
            "  1) Nova Hub                           01/00/2027  04:35:09      v0.988\n"
            "  2) Starship Junkyard                  01/00/2027  04:17:57      v0.988\n"
            "  3) Eye of the Storm                   03/00/2028  02:50:46      v0.988\n"
            "  4) The Eclipse                        01/01/2027  00:00:01      v0.988\n"
            "  7) No Recons Recieved\n")
    boards = game_status.parse_bbsinfo(text)
    assert boards[1].last_recon == _utc(2026, 12, 31, 4, 35, 9)
    assert boards[2].last_recon == _utc(2026, 12, 31, 4, 17, 57)
    assert boards[3].last_recon == _utc(2028, 2, 29, 2, 50, 46)   # a leap year's February
    assert boards[4].last_recon == _utc(2027, 1, 1, 0, 0, 1)
    assert boards[7].last_recon is None


@pytest.mark.parametrize("stamp", ["13/00/2027  04:35:09", "00/00/2027  04:35:09",
                                   "01/00/2027  25:00:00", "02/30/2027  01:00:00"])
def test_bbsinfo_impossible_dates_read_as_unknown(stamp):
    text = f"  2) Starship Junkyard                  {stamp}      v0.988\n"
    board = game_status.parse_bbsinfo(text)[2]
    assert board.last_recon is None and board.version == "v0.988"


def test_routes_say_which_boards_the_game_has_no_routing_for():
    assert game_status.parse_routes(routes(missing=(3,))) == {1: True, 2: True, 3: False}


# ── the world ─────────────────────────────────────────────────────────────

@pytest.fixture
def world(tmp_path, monkeypatch):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False},
                           poolclass=StaticPool)
    Session = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    Base.metadata.create_all(bind=engine)
    db = Session()

    bre = League(league_id="555", game_type="B", name="BRE 555")
    ib = League(league_id="902", game_type="I", name="IB 902")
    other = League(league_id="777", game_type="F", name="FE 777")
    hub = Client(client_id="hub", client_secret="x", bbs_name="Nova Hub")
    alpha = Client(client_id="alpha", client_secret=get_password_hash(SECRET), bbs_name="Alpha",
                   last_seen=utcnow())
    bravo = Client(client_id="bravo", client_secret="x", bbs_name="Bravo", last_seen=utcnow())
    admin = SysopUser(username="admin", email="admin@hub.example", hashed_password="x",
                      is_superuser=True)
    alice = SysopUser(username="alice", email="alice@example.com", idp_subject="user_alice")
    bob = SysopUser(username="bob", email="bob@example.com", idp_subject="user_bob")
    db.add_all([bre, ib, other, hub, alpha, bravo, admin, alice, bob])
    db.flush()
    alpha.owners.append(alice)
    db.add_all([
        LeagueMembership(client=hub, league=bre, bbs_index=1),
        LeagueMembership(client=alpha, league=bre, bbs_index=2),
        LeagueMembership(client=bravo, league=bre, bbs_index=3),
        LeagueMembership(client=alpha, league=ib, bbs_index=2),
    ])
    db.commit()

    def override_get_db():
        session = Session()
        try:
            yield session
        finally:
            session.close()

    acting = {"user": admin}
    saved = {a: dict(a.dependency_overrides) for a in (app, management_app, service_app)}
    for a in (app, management_app, service_app):
        a.dependency_overrides[get_db] = override_get_db
        a.dependency_overrides[get_current_user] = lambda: Session().get(SysopUser, acting["user"].id)
    rate_limiter._attempts.clear()
    rate_limiter._lockouts.clear()

    class FakeConfig(dict):
        def get(self, section, default=None):
            return {"server": {"data_dir": str(tmp_path)},
                    "hub": {"bbs_index": "01"}}.get(section, default)

    from backend.api.management import clients as clients_api, leagues as leagues_api
    for module in (packets_api, clients_api, leagues_api):
        monkeypatch.setattr(module, "get_config", lambda: FakeConfig())

    users = {"admin": admin, "alice": alice, "bob": bob}

    class World:
        pass

    w = World()
    w.http = TestClient(app, base_url="https://testserver")
    w.db, w.bre, w.ib, w.other = db, bre, ib, other
    w.hub, w.alpha, w.bravo = hub, alpha, bravo
    w.data_dir = tmp_path
    w.act_as = lambda name: acting.update(user=users[name])
    yield w
    db.close()
    for a, overrides in saved.items():
        a.dependency_overrides.clear()
        a.dependency_overrides.update(overrides)


def _bearer(w):
    r = w.http.post(TOKEN_URL, data={"grant_type": "client_credentials", "client_id": "alpha",
                                     "client_secret": SECRET}, headers={"User-Agent": UA})
    assert r.status_code == 200, r.text
    return {"Authorization": r.json()["token_type"].capitalize() + " " + r.json()["access_token"],
            "User-Agent": UA}


def _poll(w, league_id, when=None):
    w.db.add(ClientLeaguePoll(client_id=w.alpha.id, league_id=league_id,
                              first_poll_at=when or utcnow(), last_poll_at=when or utcnow()))
    w.db.commit()


def _waiting(w, name, dest, age, league=None, downloaded=False):
    lg = league or w.bre
    w.db.add(Packet(filename=name, league_id=lg.id, source_bbs_index="01",
                    dest_bbs_index=dest, sequence_number=1, file_size=1,
                    dest_client_id=board_clients(w.db, lg.id).get(dest.upper()),   # #409
                    uploaded_at=utcnow() - age, processed_at=utcnow() - age,
                    downloaded_at=utcnow() if downloaded else None))
    w.db.commit()


def _listings(w, info, route_text=None):
    run = ProcessingRun(status="completed")
    w.db.add(run)
    w.db.flush()
    w.db.add(ProcessingRunFile(processing_run_id=run.id, league_id=w.bre.id, file_type="bbsinfo",
                               filename="bbsinfo.lst", file_data=info))
    w.db.add(ProcessingRunFile(processing_run_id=run.id, league_id=w.bre.id, file_type="routes",
                               filename="routes.lst", file_data=route_text or routes()))
    w.db.commit()


def _healthy_game(w, alpha_version="v0.988", heard=None):
    now = utcnow()
    _listings(w, bbsinfo([(1, "Nova Hub", now, "v0.988"),
                          (2, "Alpha", heard or now, alpha_version),
                          (3, "Bravo", now, "v0.988")]))


def _status(w, league="555B"):
    rows = game_status.for_client(w.db, w.alpha, 1, w.data_dir)
    return next(r for r in rows if f"{r.league.league_id}{r.league.game_type}" == league)


# ── recording polls ───────────────────────────────────────────────────────

def test_a_listing_is_recorded_with_the_clients_software(world):
    w = world
    headers = _bearer(w)
    assert w.http.get("/service/api/v1/leagues/555B/packets", headers=headers).status_code == 200
    w.db.expire_all()
    poll = w.db.get(ClientLeaguePoll, (w.alpha.id, w.bre.id))
    assert poll is not None and poll.last_user_agent == UA
    assert w.db.get(Client, w.alpha.id).last_user_agent == UA


def test_polls_are_written_at_most_once_a_minute(world):
    w = world
    headers = _bearer(w)
    w.http.get("/service/api/v1/leagues/555B/packets", headers=headers)
    w.db.expire_all()
    first = w.db.get(ClientLeaguePoll, (w.alpha.id, w.bre.id)).last_poll_at
    w.http.get("/service/api/v1/leagues/555B/packets", headers=headers)
    w.db.expire_all()
    assert w.db.get(ClientLeaguePoll, (w.alpha.id, w.bre.id)).last_poll_at == first

    w.db.get(ClientLeaguePoll, (w.alpha.id, w.bre.id)).last_poll_at = first - dt.timedelta(minutes=2)
    w.db.commit()
    w.http.get("/service/api/v1/leagues/555B/packets", headers=headers)
    w.db.expire_all()
    assert w.db.get(ClientLeaguePoll, (w.alpha.id, w.bre.id)).last_poll_at > first


def test_a_poll_of_a_league_it_is_not_in_is_recorded_and_shown(world):
    w = world
    headers = _bearer(w)
    assert w.http.get("/service/api/v1/leagues/777F/packets", headers=headers).json() == {"packets": []}
    assert w.http.get("/service/api/v1/leagues/999B/packets", headers=headers).json() == {"packets": []}
    w.db.expire_all()
    assert w.db.get(ClientLeaguePoll, (w.alpha.id, w.other.id)) is not None
    assert w.db.query(ClientLeaguePoll).count() == 1   # 999B does not exist
    assert _status(w, "777F").state == "not_member"


def test_a_failing_poll_record_does_not_break_the_listing(world, monkeypatch):
    w = world
    headers = _bearer(w)

    monkeypatch.setattr(packets_api, "ClientLeaguePoll", None)   # db.get(None, ...) raises
    assert w.http.get("/service/api/v1/leagues/555B/packets", headers=headers).status_code == 200


# ── the states ────────────────────────────────────────────────────────────

def test_the_eots_case_a_member_that_never_polls_with_packets_waiting(world):
    w = world
    _listings(w, bbsinfo([(1, "Nova Hub", utcnow(), "v0.988"), (2, None, None, None),
                          (3, "Bravo", utcnow(), "v0.988")]), routes(missing=(2,)))
    for n in range(3):
        _waiting(w, f"555B0102.00{n}", "02", dt.timedelta(days=60 - n))
    s = _status(w)
    assert s.state == "not_polling"
    assert s.waiting == 3 and s.oldest_waiting_at < utcnow() - dt.timedelta(days=59)
    assert s.game.heard is False and s.game.routing_missing is True


def test_offline_comes_before_the_league(world):
    w = world
    _poll(w, w.bre.id, utcnow() - dt.timedelta(hours=3))
    w.alpha.last_seen = utcnow() - dt.timedelta(hours=3)
    w.db.commit()
    s = _status(w)
    assert s.state == "offline" and "3 h" in s.state_detail


def test_a_client_keeping_its_token_is_online_while_it_polls(world):
    w = world
    w.alpha.last_seen = utcnow() - dt.timedelta(hours=18)    # the token it still uses
    w.db.commit()
    _poll(w, w.bre.id)
    _healthy_game(w)
    assert _status(w).state == "ok"
    assert _status(w, "902I").state == "not_polling"


def test_stopped_polling_this_league_while_polling_others(world):
    w = world
    _poll(w, w.bre.id, utcnow() - dt.timedelta(hours=5))
    assert _status(w).state == "stopped_polling"


def test_backlog_when_the_oldest_waiting_packet_is_over_a_day(world):
    w = world
    _poll(w, w.bre.id)
    _healthy_game(w)
    _waiting(w, "555B0102.001", "02", dt.timedelta(hours=30))
    _waiting(w, "555B0102.002", "02", dt.timedelta(hours=40), downloaded=True)
    s = _status(w)
    assert s.state == "backlog" and s.waiting == 1
    assert [p.filename for p in s.waiting_packets] == ["555B0102.001"]


def test_game_silent_when_the_last_recon_is_old_at_the_last_run(world):
    w = world
    _poll(w, w.bre.id)
    _healthy_game(w, heard=utcnow() - dt.timedelta(days=3))
    s = _status(w)
    assert s.state == "game_silent" and "before the last run" in s.state_detail


def test_out_of_date_when_its_game_is_not_the_hubs(world):
    w = world
    _poll(w, w.bre.id)
    _healthy_game(w, alpha_version="v0.987")
    s = _status(w)
    assert s.state == "out_of_date" and s.state_detail == "v0.987, hub v0.988"


# Prod 015F, Dec 2026 (#242): board 3 sends mail for 6 straight there.
FE_015_ROUTES = """Routing Paths of BBS #  1
-------------------------
To BBS #2: 1->2
To BBS #3: 1->3

Routing Paths of BBS #  2
-------------------------
To BBS #1: 2->1
To BBS #3: 2->1->3
To BBS #6: 2->1->6

Routing Paths of BBS #  3
-------------------------
To BBS #1: 3->1
To BBS #2: 3->1->2
To BBS #6: 3->6
"""


def test_route_paths_are_read_per_board():
    paths = game_status.parse_route_paths(FE_015_ROUTES)
    assert paths[2][6] == [2, 1, 6]
    assert paths[3][6] == [3, 6]
    assert game_status.bypasses(paths[2], 1) == []
    assert game_status.bypasses(paths[3], 1) == ["3->6"]
    # The hub's own routes go direct by definition.
    assert game_status.bypasses({1: [3, 1]}, 1) == []


def _bravo_status(w):
    return next(r for r in game_status.for_league(w.db, w.bre, 1, w.data_dir)
                if r.member.bbs_index == 3)


def test_a_board_whose_routes_skip_the_hub_routes_around_it(world):
    w = world
    now = utcnow()
    _listings(w, bbsinfo([(1, "Nova Hub", now, "v0.988"), (2, "Alpha", now, "v0.988"),
                          (3, "Bravo", now, "v0.988")]), FE_015_ROUTES)
    g = _bravo_status(w)
    assert game_status.game_state(g, False) == ("routes_around_hub", "ROUTEINFO 3->6")
    alpha = _status(w)
    assert alpha.game.bypasses == [] and game_status.game_state(alpha, False)[0] == "ok"


def test_packets_sent_straight_to_another_member_route_around_the_hub(world):
    w = world
    _poll(w, w.bre.id)
    _healthy_game(w)
    for name, src, dst, age in [("555B0203.001", "02", "03", dt.timedelta(days=1)),
                                ("555B0203.002", "02", "03", dt.timedelta(hours=1)),
                                ("555B0203.900", "02", "03", dt.timedelta(days=30)),
                                ("555B0201.003", "02", "01", dt.timedelta(hours=1)),
                                ("BRNODES.555", "00", "03", dt.timedelta(hours=1))]:
        w.db.add(Packet(filename=name, league_id=w.bre.id, source_bbs_index=src,
                        dest_bbs_index=dst, sequence_number=1, file_size=1,
                        uploaded_at=utcnow() - age, processed_at=utcnow() - age))
    w.db.commit()
    s = _status(w)
    assert s.state == "routes_around_hub"
    assert s.state_detail == "2 packet(s) sent direct in 7 days, newest 555B0203.002"


def test_a_league_the_hub_does_not_route_never_routes_around_it(world):
    w = world
    w.bre.hub_routes_mail = False
    w.db.commit()
    now = utcnow()
    _listings(w, bbsinfo([(1, "Nova Hub", now, "v0.988"), (2, "Alpha", now, "v0.988"),
                          (3, "Bravo", now, "v0.988")]), FE_015_ROUTES)
    w.db.add(Packet(filename="555B0302.001", league_id=w.bre.id, source_bbs_index="03",
                    dest_bbs_index="02", sequence_number=1, file_size=1, uploaded_at=now))
    w.db.commit()
    g = _bravo_status(w)
    assert game_status.game_state(g, False) == ("ok", None)


def test_ok(world):
    w = world
    _poll(w, w.bre.id)
    _healthy_game(w)
    _waiting(w, "555B0102.001", "02", dt.timedelta(minutes=5))
    s = _status(w)
    assert (s.state, s.waiting) == ("ok", 1)
    assert s.game.line.startswith("  2) Alpha")


def test_the_hubs_own_board_has_no_queue(world):
    w = world
    _waiting(w, "555B0201.001", "01", dt.timedelta(days=5))
    rows = game_status.for_league(w.db, w.bre, 1, w.data_dir)
    hub = next(r for r in rows if r.member.bbs_index == 1)
    assert hub.waiting is None and hub.state == "ok"


# ── IB: the TimeCheck ─────────────────────────────────────────────────────

def _ib_packet(w, name, src, dst, body):
    content = json.dumps(body).encode()
    (w.data_dir / "packets" / "processed").mkdir(parents=True, exist_ok=True)
    (w.data_dir / "packets" / "processed" / name).write_bytes(content)
    w.db.add(Packet(filename=name, league_id=w.ib.id, source_bbs_index=src, dest_bbs_index=dst,
                    sequence_number=1, file_size=len(content),
                    checksum=hashlib.sha256(content).hexdigest()))
    w.db.commit()


def test_ib_is_heard_by_the_timecheck_it_answers(world):
    w = world
    _poll(w, w.ib.id)
    answered = utcnow() - dt.timedelta(hours=2)
    _ib_packet(w, "L902-1-1-0.BRP", "01", "02",
               {"FromBoard": "Nova Hub", "ToBoard": "Alpha #1", "Version": "0.2.6", "TimeChecks": []})
    _ib_packet(w, "L902-2-1-0.BRP", "02", "01", {
        "FromBoard": "Alpha #1", "ToBoard": "Nova Hub", "Version": "0.2.5",
        "TimeChecks": [
            {"From": "Nova Hub", "To": "Alpha #1", "Sent": "2099-01-01T00:00:00Z"},
            {"From": "Alpha #1", "To": "Nova Hub", "Sent": answered.strftime("%Y-%m-%dT%H:%M:%SZ")},
        ]})
    s = _status(w, "902I")
    assert s.game.source == "timecheck" and s.game.heard
    assert s.game.last_heard == answered.replace(microsecond=0)   # its answer, not the hub's ping
    # Any version from the league's minimum up may play: unlike the hub's is fine.
    assert (s.state, s.state_detail) == ("ok", None)


def test_ib_with_no_answer_is_silent(world):
    w = world
    _poll(w, w.ib.id)
    _ib_packet(w, "L902-2-1-0.BRP", "02", "01",
               {"FromBoard": "Alpha #1", "Version": "0.2.6", "TimeChecks": []})
    assert _status(w, "902I").state == "game_silent"


def test_ib_is_heard_by_an_echo_alone(world):
    # Prod 015I, Nov 2026: The Eclipse's packets carried its echoes of the hub's
    # probes and no probe of its own, and the console said nothing was answered.
    w = world
    _poll(w, w.ib.id)
    arrived = utcnow() - dt.timedelta(minutes=20)
    _ib_packet(w, "L902-2-1-1.BRP", "02", "01", {
        "FromBoard": "Alpha #1", "ToBoard": "Nova Hub", "Version": "0.2.6",
        "TimeChecks": [{"From": "Nova Hub", "To": "Alpha #1", "Sent": "2026-11-01T03:55:41Z"}]})
    w.db.query(Packet).filter(Packet.filename == "L902-2-1-1.BRP").update({"uploaded_at": arrived})
    w.db.commit()
    s = _status(w, "902I")
    assert s.game.heard and s.game.last_heard == arrived    # its arrival, not the hub's clock
    assert s.state == "ok"


def test_ib_is_silent_after_hours_not_days(world):
    # IB answers on every planetary run (minutes apart), so the BRE allowance of
    # two days would hide a board whose maintenance has stopped.
    w = world
    _poll(w, w.ib.id)
    answered = utcnow() - game_status.IB_SILENT_AFTER - dt.timedelta(minutes=5)
    _ib_packet(w, "L902-2-1-1.BRP", "02", "01", {
        "FromBoard": "Alpha #1", "Version": "0.2.6",
        "TimeChecks": [{"From": "Alpha #1", "To": "Nova Hub",
                        "Sent": answered.strftime("%Y-%m-%dT%H:%M:%SZ")}]})
    s = _status(w, "902I")
    assert s.state == "game_silent" and s.state_detail == "last heard 3 h ago"


def test_ib_is_heard_by_the_hub_games_round_trip_when_its_packets_are_older(world):
    w = world
    _poll(w, w.ib.id)
    _ib_packet(w, "L902-2-1-1.BRP", "02", "01",
               {"FromBoard": "Alpha #1", "Version": "0.2.6", "TimeChecks": []})
    seen = (utcnow() - dt.timedelta(minutes=10)).replace(microsecond=0)
    config = _hub_game(w, {"TravelSeen": {"Alpha #1": seen.strftime("%Y-%m-%dT%H:%M:%SZ")}})
    s = _ib_status(w, config)
    assert s.game.heard and s.game.last_heard == seen
    assert s.state == "ok"


def _hub_game(w, world, rules=None, held=()):
    """The hub's own IB game for 902I, and a config naming it."""
    from tests.conftest import install_game
    config = {"server": {"data_dir": str(w.data_dir)}, "hub": {"bbs_index": "01"}}
    if w.ib.install is None:
        install_game(w.db, config, w.ib, w.data_dir / "drive_c")
    else:
        config["games"] = {"root": str(w.data_dir / "drive_c" / "leagues"),
                           "drive_c": str(w.data_dir / "drive_c")}
    folder = w.data_dir / "drive_c" / "leagues" / "I902"
    (folder / "held").mkdir(parents=True, exist_ok=True)
    (folder / "world.json").write_text(json.dumps(world))
    (folder / "config.json").write_text(json.dumps(rules or {"LostForcesDays": 3}))
    (folder / "ibnodes.dat").write_text("1\nNova Hub\n-\n-\n-\n-\n\n2\nAlpha #1\n-\n-\n-\n-\n")
    for name, body in held:
        (folder / "held" / name).write_text(json.dumps(body))
    return config


def _ib_status(w, config):
    return next(r for r in game_status.for_client(w.db, w.alpha, 1, w.data_dir, config)
                if r.league.id == w.ib.id)


def _answering(w, version="0.2.6", ruleset="9d74df21", protocol=None):
    _poll(w, w.ib.id)
    _ib_packet(w, "L902-1-1-0.BRP", "01", "00",
               {"FromBoard": "Nova Hub", "Version": "0.2.7", "Ruleset": "9d74df21",
                "Protocol": 5})
    _ib_packet(w, "L902-2-1-0.BRP", "02", "01", {
        "FromBoard": "Alpha #1", "Version": version, "Ruleset": ruleset,
        **({"Protocol": protocol} if protocol is not None else {}),
        "TimeChecks": [{"From": "Alpha #1", "To": "Nova Hub",
                        "Sent": utcnow().strftime("%Y-%m-%dT%H:%M:%SZ")}]})


def test_ib_held_when_the_hubs_game_holds_its_packets(world):
    w = world
    _answering(w)
    config = _hub_game(w, {"LastPacketFrom": {"Alpha #1": "01/01/2026  00:00:00 UTC"}}, held=[
        ("L902-2-9-0.brp", {"FromBoard": "Alpha #1", "FromNode": 2, "Protocol": 6})])
    _ib_packet(w, "L902-1-2-2.BRP", "01", "02",
               {"FromBoard": "Nova Hub", "Notice": "your packets are being held here: " + "x" * 600})
    s = _ib_status(w, config)
    assert s.state == "held", s.state_detail
    assert s.state_detail.startswith("its packets use a format the hub's copy of the game "
                                     "cannot read; "
                                     "1 for protocol. It was told: your packets are being held")
    assert s.game.protocol_held and s.game.held == {"protocol": 1}
    assert len(s.game.notice) == game_status.NOTICE_KEPT


def test_ib_below_the_leagues_minimum_not_the_hubs_version(world):
    w = world
    _answering(w, version="0.2.6")
    s = _ib_status(w, _hub_game(w, {}, rules={"MinBoardVersion": "0.2.7"}))
    assert (s.state, s.state_detail) == ("below_min", "0.2.6, league requires 0.2.7")
    # The hub runs 0.2.7 too, but only the league's minimum is a requirement.
    s = _ib_status(w, _hub_game(w, {}, rules={"MinBoardVersion": "0.2.5"}))
    assert s.state == "ok"


def test_ib_other_rules_when_its_ruleset_is_not_the_leagues(world):
    w = world
    _answering(w, ruleset="11111111")
    s = _ib_status(w, _hub_game(w, {"BoardRuleset": {"Alpha #1": "11111111"},
                                    "TravelTimes": {"Alpha #1": 0.5},
                                    "TravelSeen": {"Alpha #1": "2026-11-01T04:54:02Z"}}))
    assert (s.state, s.state_detail) == (
        "other_rules", "board's ruleset 11111111, league's 9d74df21. Normal for a short time "
                       "after a game update or a rules change")
    assert s.game.round_trip_days == 0.5
    assert s.game.round_trip_seen == dt.datetime(2026, 11, 1, 4, 54, 2)


def test_ib_rulesets_on_different_protocols_are_not_compared(world):
    """#344: right after a game update the board's fingerprint and the hub's
    differ with identical settings. Neutral, not a warning."""
    w = world
    _answering(w, ruleset="00316abf", protocol=6)
    s = _ib_status(w, _hub_game(w, {"BoardRuleset": {"Alpha #1": "00316abf"}}))
    assert s.state == "rules_pending"
    assert s.state_detail == ("board states protocol 6, the hub's last packet protocol 5; "
                              "the rulesets are compared once both state the same one")
    assert (s.game.protocol, s.game.hub_protocol) == (6, 5)
    assert game_status.STATES["rules_pending"] == "Updated; waiting for the hub's next packet"


def test_ib_rulesets_on_the_same_protocol_still_differ(world):
    w = world
    _answering(w, ruleset="00316abf", protocol=5)
    s = _ib_status(w, _hub_game(w, {"BoardRuleset": {"Alpha #1": "00316abf"}}))
    assert s.state == "other_rules" and s.state_detail.startswith("board's ruleset 00316abf")


def test_ib_a_hub_game_record_newer_than_the_packets_has_no_known_protocol(world):
    """The hub game's BoardRuleset replaces the packet's; its protocol is unknown,
    so the rulesets are compared as before."""
    import os
    w = world
    _answering(w, ruleset="00316abf", protocol=6)
    config = _hub_game(w, {"BoardRuleset": {"Alpha #1": "22222222"}})
    # Saved after the upload, explicitly: a file's mtime can read a hair
    # behind utcnow() on a coarse filesystem clock (CI, #367).
    later = (dt.datetime.now() + dt.timedelta(minutes=5)).timestamp()
    os.utime(w.data_dir / "drive_c" / "leagues" / "I902" / "world.json", (later, later))
    s = _ib_status(w, config)
    assert s.game.ruleset == "22222222" and s.game.protocol is None
    assert s.state == "other_rules"


def test_ib_equal_fingerprints_on_different_protocols_are_not_compared_either(world):
    """#367 F5: equality across protocols means no more than a difference."""
    w = world
    _answering(w, protocol=6)                       # both 9d74df21; hub 5, board 6
    s = _ib_status(w, {"server": {"data_dir": str(w.data_dir)}})
    assert s.state == "rules_pending"


def test_ib_the_world_fingerprint_has_no_protocol(world):
    """#367 F2: with no hub packet stating a ruleset, the world's LeagueRuleset
    is compared as before, whatever protocol the board states."""
    w = world
    _poll(w, w.ib.id)
    _ib_packet(w, "L902-1-1-0.BRP", "01", "00", {"FromBoard": "Nova Hub", "Version": "0.3.2"})
    _ib_packet(w, "L902-2-1-0.BRP", "02", "01", {
        "FromBoard": "Alpha #1", "Version": "0.3.2", "Ruleset": "11111111", "Protocol": 7,
        "TimeChecks": [{"From": "Alpha #1", "To": "Nova Hub",
                        "Sent": utcnow().strftime("%Y-%m-%dT%H:%M:%SZ")}]})
    s = _ib_status(w, _hub_game(w, {"LeagueRuleset": "9d74df21"}))
    assert s.game.league_ruleset == "9d74df21" and s.game.hub_protocol is None
    assert s.state == "other_rules"


def test_ib_a_world_record_older_than_the_upload_keeps_the_uploads_ruleset(world):
    """#367 F3: a packet the hub's game hasn't processed yet is newer than the
    world's BoardRuleset."""
    import os
    w = world
    config = _hub_game(w, {"BoardRuleset": {"Alpha #1": "22222222"}})
    past = (dt.datetime.now() - dt.timedelta(hours=1)).timestamp()
    os.utime(w.data_dir / "drive_c" / "leagues" / "I902" / "world.json", (past, past))
    _answering(w, ruleset="00316abf", protocol=6)
    s = _ib_status(w, config)
    assert (s.game.ruleset, s.game.protocol) == ("00316abf", 6)
    assert s.state == "rules_pending"


def test_ib_the_ruleset_is_found_past_the_newest_timecheck(world):
    """#367 F4: the newest packet answers a TimeCheck without a ruleset; the
    one before states it."""
    w = world
    _answering(w, ruleset="00316abf", protocol=6)
    _ib_packet(w, "L902-2-2-0.BRP", "02", "01", {
        "FromBoard": "Alpha #1", "Version": "0.3.2",
        "TimeChecks": [{"From": "Alpha #1", "To": "Nova Hub",
                        "Sent": utcnow().strftime("%Y-%m-%dT%H:%M:%SZ")}]})
    s = _ib_status(w, {"server": {"data_dir": str(w.data_dir)}})
    assert s.game.heard and (s.game.ruleset, s.game.protocol) == ("00316abf", 6)
    assert s.state == "rules_pending"


def test_ib_the_hubs_ruleset_is_found_past_a_packet_without_one(world):
    w = world
    _answering(w, ruleset="00316abf", protocol=6)
    _ib_packet(w, "L902-1-2-0.BRP", "01", "00", {"FromBoard": "Nova Hub", "Version": "0.2.7"})
    s = _ib_status(w, {"server": {"data_dir": str(w.data_dir)}})
    assert (s.game.league_ruleset, s.game.hub_protocol, s.game.hub_version) == ("9d74df21", 5, "0.2.7")


def test_rules_pending_is_not_an_issue_on_the_clients_list(world):
    """#367 F1."""
    w = world
    _poll(w, w.bre.id)
    _healthy_game(w)
    _answering(w, protocol=6)
    assert _ib_status(w, {"server": {"data_dir": str(w.data_dir)}}).state == "rules_pending"
    by_name = {c["bbs_name"]: c for c in w.http.get(f"{API}/clients").json()}
    assert by_name["Alpha"]["league_issues"] == []


def test_ib_with_no_hub_game_configured_reads_the_packets_alone(world):
    w = world
    _answering(w, ruleset="11111111")
    s = _ib_status(w, {"server": {"data_dir": str(w.data_dir)}})
    assert s.state == "other_rules" and s.game.round_trip_days is None


# ── the API, and who sees what ────────────────────────────────────────────

def test_the_client_page_lists_its_leagues(world):
    w = world
    _poll(w, w.bre.id)
    _healthy_game(w)
    body = w.http.get(f"{API}/clients/{w.alpha.id}/league-status").json()
    assert body["tracking_since"].endswith("Z") or "+00:00" in body["tracking_since"]
    by_league = {r["full_id"]: r for r in body["rows"]}
    assert by_league["555B"]["state"] == "ok" and by_league["555B"]["bbs_index"] == 2
    assert by_league["555B"]["user_agent"] is None   # set by a real poll, not _poll
    assert by_league["902I"]["state"] == "not_polling"


def test_a_sysop_sees_their_own_client_and_no_other(world):
    w = world
    w.act_as("alice")
    assert w.http.get(f"{API}/clients/{w.alpha.id}/league-status").status_code == 200
    assert w.http.get(f"{API}/clients/{w.bravo.id}/league-status").status_code == 404
    w.act_as("bob")
    assert w.http.get(f"{API}/clients/{w.alpha.id}/league-status").status_code == 404


def test_on_the_league_page_a_sysop_gets_only_the_game_view_of_others(world):
    w = world
    _listings(w, bbsinfo([(1, "Nova Hub", utcnow(), "v0.988"), (2, "Alpha", utcnow(), "v0.988"),
                          (3, None, None, None)]))
    _waiting(w, "555B0103.001", "03", dt.timedelta(days=3))
    w.act_as("alice")
    rows = {r["bbs_name"]: r for r in w.http.get(f"{API}/leagues/{w.bre.id}/member-status").json()["rows"]}
    assert rows["Alpha"]["restricted"] is False
    bravo = rows["Bravo"]
    assert bravo["restricted"] is True
    assert bravo["waiting"] is None and bravo["last_poll_at"] is None and bravo["user_agent"] is None
    assert bravo["state"] == "game_silent"                 # the game's view, not "not_polling"
    w.act_as("bob")
    assert w.http.get(f"{API}/leagues/{w.bre.id}/member-status").status_code == 404
    w.act_as("admin")
    rows = {r["bbs_name"]: r for r in w.http.get(f"{API}/leagues/{w.bre.id}/member-status").json()["rows"]}
    assert rows["Bravo"]["state"] == "not_polling" and rows["Bravo"]["waiting"] == 1


def test_the_clients_list_marks_a_bbs_with_a_league_needing_attention(world):
    w = world
    _poll(w, w.bre.id)
    _healthy_game(w)
    by_name = {c["bbs_name"]: c for c in w.http.get(f"{API}/clients").json()}
    assert by_name["Alpha"]["league_issues"] == ["902I: Never polled this league"]


# ── the clients list, in one pass (#363) ─────────────────────────────────

def test_for_clients_gives_each_client_what_for_client_does(world):
    w = world
    _poll(w, w.bre.id)
    _healthy_game(w)
    _waiting(w, "555B0103.001", "03", dt.timedelta(days=3))
    clients = [w.hub, w.alpha, w.bravo]
    together = game_status.for_clients(w.db, clients, 1, w.data_dir)
    assert set(together) == {c.id for c in clients}
    for c in clients:
        alone = game_status.for_client(w.db, c, 1, w.data_dir)
        assert ([(s.league.id, s.state, s.state_detail, s.waiting) for s in together[c.id]]
                == [(s.league.id, s.state, s.state_detail, s.waiting) for s in alone])
    assert game_status.for_clients(w.db, [], 1, w.data_dir) == {}


def test_a_listing_whose_body_was_purged_falls_back_to_the_one_before(world):
    """Retention empties old file bodies; the newest with a body is the one read."""
    w = world
    _poll(w, w.bre.id)
    _healthy_game(w)
    _listings(w, "kept")
    w.db.query(ProcessingRunFile).filter(ProcessingRunFile.file_data == "kept").update(
        {ProcessingRunFile.file_data: None})
    w.db.commit()
    assert _status(w).state == "ok" and _status(w).game.heard


def test_the_clients_list_counts_a_day_and_finds_the_last_packet_either_way(world):
    w = world
    now = utcnow()

    def packet(name, league, src, dest, age):
        w.db.add(Packet(filename=name, league_id=league.id, source_bbs_index=src,
                        dest_bbs_index=dest, sequence_number=1, file_size=1,
                        uploaded_at=now - age))

    packet("555B0201.001", w.bre, "02", "01", dt.timedelta(hours=2))      # sent, today
    packet("555B0201.002", w.bre, "02", "01", dt.timedelta(days=3))       # sent, before
    packet("555B0102.001", w.bre, "01", "02", dt.timedelta(hours=30))     # received, before
    packet("902I0102.001", w.ib, "01", "02", dt.timedelta(minutes=5))     # received, newest
    packet("555B0301.001", w.bre, "03", "01", dt.timedelta(minutes=1))    # Bravo's, not Alpha's
    w.db.commit()
    by_name = {c["bbs_name"]: c for c in w.http.get(f"{API}/clients").json()}
    alpha = by_name["Alpha"]
    assert alpha["packets_sent_24h"] == 1 and alpha["packets_received_24h"] == 1
    from backend.services.stats_service import StatsService
    stats = StatsService(w.db)
    assert alpha["last_seen"] == stats.format_timestamp(now - dt.timedelta(minutes=5))
    full = stats.get_client_stats(w.alpha.id)
    assert full["total_sent"] == 2 and full["total_received"] == 2
    brief = stats.get_client_stats(w.alpha.id, totals=False)
    assert brief["total_sent"] is None and brief["total_received"] is None
    assert {k: brief[k] for k in ("sent_24h", "received_24h", "last_seen")} == \
        {k: full[k] for k in ("sent_24h", "received_24h", "last_seen")}
    assert by_name["Nova Hub"]["last_seen"] == stats.format_timestamp(now - dt.timedelta(minutes=1))


def test_a_queue_longer_than_the_list_is_counted_whole(world):
    w = world
    for n in range(game_status.WAITING_LISTED + 3):
        _waiting(w, f"555B0102.{n:03d}", "02", dt.timedelta(minutes=60 - n))
    s = _status(w)
    assert s.waiting == game_status.WAITING_LISTED + 3
    assert len(s.waiting_packets) == game_status.WAITING_LISTED
    assert s.waiting_packets[0].filename == "555B0102.000"
    assert s.oldest_waiting_at == s.waiting_packets[0].processed_at


def test_the_clients_list_reads_one_snapshot(tmp_path):
    """A commit landing while the list is read is not half seen (#363 F1)."""
    from backend.core.database import read_snapshot
    engine = create_engine(f"sqlite:///{tmp_path / 'snap.db'}")
    with engine.begin() as conn:
        conn.exec_driver_sql("PRAGMA journal_mode=WAL")
    Base.metadata.create_all(bind=engine)
    Session = sessionmaker(bind=engine)
    reader, writer = Session(), Session()
    try:
        read_snapshot(reader)
        read_snapshot(reader)                       # a second call is harmless
        assert reader.query(Client).count() == 0
        writer.add(Client(client_id="late", client_secret="x", bbs_name="Late"))
        writer.commit()
        assert reader.query(Client).count() == 0, "the reader still sees its snapshot"
        reader.rollback()
        assert reader.query(Client).count() == 1, "and the next one sees the commit"
    finally:
        reader.close()
        writer.close()
        engine.dispose()


@pytest.mark.parametrize("raw, index", [("01", 1), ("1", 1), ("10", 10), ("0A", 1), ("0a", 1),
                                        (None, 1)])
def test_the_hubs_index_is_read_as_the_nodelist_reads_it(raw, index):
    """#378: decimal, as the nodelist generator reads it. Hex took a hub on 10
    for board 16, and so stopped watching that member. Packet comparisons
    take the same board, in packet names' hex."""
    from backend.services.providers.base import hub_hex
    hub = {} if raw is None else {"bbs_index": raw}
    assert game_status.hub_index_from({"hub": hub}) == index
    assert hub_hex({"hub": hub}) == f"{index:02X}"


def test_a_day_00_before_the_first_date_there_is_reads_as_unknown():
    """#385: not an OverflowError that loses the whole listing."""
    assert game_status._local_to_utc("01/00/0001 04:35:09") is None
