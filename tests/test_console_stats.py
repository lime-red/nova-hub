"""What the console counts, and the scripts' config (#92).

The dashboard's 24-hour cards and a league's processed and run counts were
always zero; the activity chart was a query an hour. A script given --config
never passed it to the app it started, and /health told anyone who asked
what the database error was.
"""
import importlib
import os
import sys
from datetime import timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

sys.path.insert(0, str(Path(__file__).parent.parent))

import main
from main import app, management_app, service_app
from backend.core.clock import utcnow
from backend.core.database import get_db
from backend.core.security import get_current_user, require_admin
from backend.models.database import (
    Base, Client, League, Packet, ProcessingRun, ProcessingRunDay, ProcessingRunFile,
    ProcessingRunLeague, SysopUser,
)
from backend.services.stats_service import StatsService

ROOT = Path(__file__).parent.parent


@pytest.fixture
def db():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False},
                           poolclass=StaticPool)
    Base.metadata.create_all(bind=engine)
    session = sessionmaker(bind=engine)()
    session.queries = []
    event.listen(engine, "before_cursor_execute",
                 lambda conn, cur, statement, *a: session.queries.append(statement))
    yield session
    session.close()


def _packet(db, league, name, at, **kw):
    p = Packet(filename=name, league_id=league.id, source_bbs_index=name[4:6],
               dest_bbs_index=name[6:8], sequence_number=int(name[-3:]), file_size=1,
               uploaded_at=at, **kw)
    db.add(p)
    return p


@pytest.fixture
def league(db):
    lg = League(league_id="555", game_type="B", name="BRE 555")
    db.add(lg)
    db.commit()
    return lg


def test_the_dashboards_day_is_counted(db, league):
    now = utcnow()
    _packet(db, league, "555B0201.001", now - timedelta(hours=2))
    _packet(db, league, "555B0201.002", now - timedelta(days=3))
    db.add_all([ProcessingRun(started_at=now - timedelta(hours=1), status="completed"),
                ProcessingRun(started_at=now - timedelta(days=2), status="completed")])
    db.commit()

    stats = StatsService(db).get_dashboard_stats()
    assert stats["packets_24h"] == 1 and stats["processing_runs_24h"] == 1
    assert stats["total_packets"] == 2


def test_the_chart_is_one_query_however_many_hours(db, league):
    now = utcnow()
    for seq, h in enumerate((1, 1, 5, 100), start=1):
        _packet(db, league, f"555B0201.{seq:03d}", now - timedelta(hours=h, minutes=30))
    db.commit()
    db.queries.clear()

    labels, data = StatsService(db).get_activity_chart_data(hours=168)
    assert len(db.queries) == 1
    assert len(labels) == len(data) == 168
    assert sum(data) == 4
    assert data[-2] == 2 and data[-6] == 1 and data[-101] == 1


def test_the_activity_feed_does_not_query_per_packet(db, league):
    now = utcnow()
    for i in range(1, 21):
        _packet(db, league, f"555B0201.{i:03d}", now - timedelta(minutes=i))
    db.commit()

    db.queries.clear()
    feed = StatsService(db).get_recent_activity(limit=20)
    assert len(feed) == 20
    assert len(db.queries) < 10
    assert {item["type"] for item in feed} == {"upload"}


# -- a league's own counts --------------------------------------------------------

@pytest.fixture
def console(db):
    admin = SysopUser(username="admin", hashed_password="x", is_superuser=True)
    db.add(admin)
    db.commit()
    saved = {a: dict(a.dependency_overrides) for a in (app, management_app, service_app)}
    for a in (app, management_app, service_app):
        a.dependency_overrides[get_db] = lambda: db
        a.dependency_overrides[get_current_user] = lambda: admin
        a.dependency_overrides[require_admin] = lambda: admin
    yield TestClient(app, base_url="https://testserver")
    for a, overrides in saved.items():
        a.dependency_overrides.clear()
        a.dependency_overrides.update(overrides)


def test_a_leagues_processed_packets_and_runs_are_counted(db, league, console):
    now = utcnow()
    other = League(league_id="556", game_type="B", name="BRE 556")
    db.add(other)
    db.flush()
    carried, made, elsewhere = (ProcessingRun(status="completed") for _ in range(3))
    db.add_all([carried, made, elsewhere])
    db.flush()
    _packet(db, league, "555B0201.001", now, processed_at=now, processing_run_id=carried.id)
    _packet(db, league, "555B0201.002", now)
    db.add(ProcessingRunFile(processing_run_id=made.id, league_id=league.id,
                             file_type="score", filename="SCORES.TXT"))
    _packet(db, other, "556B0201.001", now, processed_at=now, processing_run_id=elsewhere.id)
    # Each run records the leagues it worked on (#223); and one rolled up by day.
    db.add_all([ProcessingRunLeague(processing_run_id=carried.id, league_id=league.id),
                ProcessingRunLeague(processing_run_id=made.id, league_id=league.id),
                ProcessingRunLeague(processing_run_id=elsewhere.id, league_id=other.id),
                ProcessingRunDay(day=now.date(), league_id=league.id, runs=5, completed=5,
                                 failed=0, problems=0, packets_processed=0, packets_failed=0,
                                 packets_unconsumed=0, packets_quarantined=0)])
    db.commit()

    stats = console.get(f"/management/api/v1/leagues/{league.id}").json()["stats"]
    assert stats == {"total_packets": 2, "processed_packets": 1, "processing_runs": 7}


# -- config and health -----------------------------------------------------------

def test_purge_retention_reaches_the_dosemu_logs(tmp_path, monkeypatch, capsys):
    import purge_retention
    data = tmp_path / "data"
    config = tmp_path / "config.toml"
    config.write_text((ROOT / "config.toml.example").read_text()
                      .replace('data_dir = "./data"', f'data_dir = "{data}"')
                      .replace('path = "./data/nova-hub.db"', f'path = "{tmp_path / "hub.db"}"'))
    config_module = importlib.import_module("backend.core.config")
    saved = config_module._config, config_module.config
    built = {}

    class Recording:
        def __init__(self, *a, **kw):
            built.update(kw)

        def preview(self):
            return {"enabled": True, "cutoff": utcnow(), "retention_days": 30, "tiers": {},
                    "rows": 0, "bytes": 0, "log_files": 3, "log_bytes": 2048}

    monkeypatch.setattr(purge_retention, "RetentionService", Recording)
    monkeypatch.setattr(sys, "argv", ["purge_retention.py", "--config", str(config), "--dry-run"])
    try:
        assert purge_retention.main() == 0
    finally:
        config_module._config, config_module.config = saved
    assert built["data_dir"] == str(data)
    assert "run logs" in capsys.readouterr().out


def test_run_hands_its_config_to_the_app(tmp_path, monkeypatch):
    import run
    config = tmp_path / "elsewhere.toml"
    config.write_text((ROOT / "config.toml.example").read_text())
    started = {}
    monkeypatch.setattr(run.uvicorn, "run", lambda *a, **kw: started.update(kw))
    monkeypatch.setattr(sys, "argv", ["run.py", "--config", str(config)])
    monkeypatch.delenv("NOVA_HUB_CONFIG", raising=False)
    run.main()
    assert os.environ.pop("NOVA_HUB_CONFIG") == str(config)


def test_health_says_unhealthy_with_a_503_and_not_why(monkeypatch):
    class Broken:
        def execute(self, *a):
            raise RuntimeError("unable to open /secret/path/nova-hub.db")

        def close(self):
            pass

    monkeypatch.setattr(main, "get_session", lambda: Broken())
    r = TestClient(app).get("/health")
    assert r.status_code == 503
    assert r.json()["database"] == "unhealthy"
    assert "secret" not in r.text


def test_the_activity_feed_reads_a_hub_on_10_as_board_0a(db, league, monkeypatch):
    """#389: the raw "10" took member 16's packets for the hub's."""
    import backend.services.stats_service as stats_service

    class Hub10:
        def get(self, key, default=None):
            return {"bbs_index": "10"} if key == "hub" else default

    monkeypatch.setattr(stats_service, "get_config", lambda: Hub10())
    now = utcnow()
    _packet(db, league, "555B0A02.001", now - timedelta(minutes=1))
    _packet(db, league, "555B100A.001", now - timedelta(minutes=2))
    db.commit()
    feed = StatsService(db).get_recent_activity(limit=5)
    assert sorted(i["type"] for i in feed) == ["download", "upload"]
    assert feed[0]["type"] == "download" and feed[1]["type"] == "upload"


def test_a_nodelist_the_hub_published_is_a_download_to_its_member(db, league):
    """#394: published from the system source "00", it read as the member
    uploading it, though members can't upload a nodelist."""
    board = Client(client_id="board02", client_secret="x", bbs_name="Board Two")
    db.add(board)
    db.flush()
    p = Packet(filename="BRNODES.555", league_id=league.id, source_bbs_index="00",
               dest_bbs_index="02", dest_client_id=board.id, sequence_number=0,
               file_size=1, uploaded_at=utcnow())
    db.add(p)
    # A member's own packet from board 00's neighbour stays an upload.
    _packet(db, league, "555B0201.001", utcnow() - timedelta(minutes=1))
    db.commit()
    feed = StatsService(db).get_recent_activity(limit=5)
    nodelist = next(i for i in feed if "BRNODES.555" in i["description"])
    assert nodelist["type"] == "download"
    assert nodelist["description"].startswith("Board Two downloaded BRNODES.555")
    packet = next(i for i in feed if "555B0201.001" in i["description"])
    assert packet["type"] == "upload"


# -- slow reads run in the thread pool (#369) ------------------------------------

THREADED_READS = {
    "dashboard": ["get_dashboard_stats", "get_recent_activity", "get_active_alerts",
                  "get_activity_chart", "get_league_chart", "get_dashboard"],
    "leagues": ["get_league_member_status", "get_league_turnaround"],
    "clients": ["get_client_league_status", "list_clients"],
    "processing": ["list_runs", "summarise_runs"],
}


@pytest.mark.parametrize("module, name", [(m, n) for m, ns in THREADED_READS.items() for n in ns])
def test_a_slow_read_is_a_plain_def_on_a_read_scope(module, name):
    """An async def's database work held the event loop, and every board's
    poll waited behind it (#363, #369). A plain def runs in the thread pool,
    where uploads commit meanwhile, so it takes get_read_scope: a slot, then
    one snapshot, then the user's scope (#397)."""
    import importlib
    import inspect

    from backend.core.scope import get_read_scope

    fn = getattr(importlib.import_module(f"backend.api.management.{module}"), name)
    assert not inspect.iscoroutinefunction(fn)
    assert inspect.signature(fn).parameters["scope"].default.dependency is get_read_scope


@pytest.fixture
def sysop_console(db):
    """A console signed in as a sysop who owns one BBS: a real get_scope."""
    from backend.models.database import Client, ClientOwner
    sysop = SysopUser(username="sysop", hashed_password="x", is_superuser=False)
    client = Client(client_id="bbs-1", client_secret="x", bbs_name="BBS One")
    db.add_all([sysop, client])
    db.commit()
    db.add(ClientOwner(client_id=client.id, sysop_user_id=sysop.id))
    db.commit()
    saved = {a: dict(a.dependency_overrides) for a in (app, management_app, service_app)}
    for a in (app, management_app, service_app):
        a.dependency_overrides[get_db] = lambda: db
        a.dependency_overrides[get_current_user] = lambda: sysop
    yield TestClient(app, base_url="https://testserver")
    for a, overrides in saved.items():
        a.dependency_overrides.clear()
        a.dependency_overrides.update(overrides)


def test_the_snapshot_begins_before_the_scope_is_read(db, sysop_console):
    """#397 F1: the sysop's boards and memberships come from the same snapshot
    as the dashboard they filter."""
    db.queries.clear()
    response = sysop_console.get("/management/api/v1/dashboard")
    assert response.status_code == 200, response.text
    statements = [q.strip().split()[0].upper() + " " + q for q in db.queries]
    begin = next(i for i, q in enumerate(db.queries) if q.strip().upper() == "BEGIN")
    owners = next(i for i, q in enumerate(db.queries) if "client_owners" in q)
    assert begin < owners, statements


def test_at_most_slow_reads_hold_a_slot_at_once():
    """#397 F2: a burst of slow page loads leaves connections for the polls."""
    import asyncio

    from backend.core import scope

    async def burst():
        held, most = 0, 0
        release = asyncio.Event()

        async def page():
            nonlocal held, most
            gen = scope.slow_read_slot()
            await gen.__anext__()
            held += 1
            most = max(most, held)
            await release.wait()
            held -= 1
            with pytest.raises(StopAsyncIteration):
                await gen.__anext__()

        tasks = [asyncio.create_task(page()) for _ in range(scope.SLOW_READS + 3)]
        await asyncio.sleep(0.05)
        waiting_at_peak = most
        release.set()
        await asyncio.gather(*tasks)
        return waiting_at_peak, most

    at_peak, most = asyncio.run(burst())
    assert at_peak == most == scope.SLOW_READS
def test_the_dashboard_reads_one_snapshot(db, league, console, monkeypatch):
    import backend.core.scope as scope
    seen = []
    real = scope.read_snapshot
    monkeypatch.setattr(scope, "read_snapshot", lambda s: (seen.append(s), real(s)))
    response = console.get("/management/api/v1/dashboard")
    assert response.status_code == 200, response.text
    assert seen == [db]
