"""The hub's timed recon request for BRE and FE (#185)."""
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient

from backend.models.database import League
from backend.services import processing_service, recon_request

NOW = datetime(2026, 12, 12, 12, 0)


def make(db, number, game, **kw):
    league = League(league_id=number, game_type=game, name=f"{number}{game}", **kw)
    db.add(league)
    db.commit()
    return league


# ── when a league is due ──────────────────────────────────────────────────
def test_off_is_never_due(db_session):
    assert not recon_request.due(make(db_session, "015", "B"), NOW)


def test_never_sent_is_due_at_once(db_session):
    assert recon_request.due(make(db_session, "015", "B", recon_request=True), NOW)


def test_due_after_its_period_and_not_before(db_session):
    league = make(db_session, "015", "F", recon_request=True, recon_request_minutes=360,
                  recon_requested_at=NOW - timedelta(minutes=359))
    assert not recon_request.due(league, NOW)
    assert recon_request.due(league, NOW + timedelta(minutes=1))


def test_ib_is_never_due(db_session):
    assert not recon_request.due(make(db_session, "015", "I", recon_request=True), NOW)


def test_only_a_runnable_game_is_asked(db_session, monkeypatch):
    ready = make(db_session, "015", "B", recon_request=True)
    stopped = make(db_session, "016", "B", recon_request=True)
    make(db_session, "017", "B")
    monkeypatch.setattr(recon_request, "league_game", lambda config, league: SimpleNamespace(
        runnable=league.id == ready.id))
    assert recon_request.due_leagues(db_session, {}, NOW) == [ready]
    assert stopped not in recon_request.due_leagues(db_session, {}, NOW)


# ── sending it ────────────────────────────────────────────────────────────
class FakeService:
    """ProcessingService with its dosemu runner and batch replaced."""
    made = []

    def __init__(self, db, config):
        self.dosemu_runner = SimpleNamespace(run_request_command=AsyncMock(
            side_effect=lambda install: {"status": install.request_status}))
        self.process_batch = AsyncMock(return_value=SimpleNamespace(
            id=7, status="completed", error_message=None))
        FakeService.made.append(self)


@pytest.fixture
def fake(monkeypatch):
    FakeService.made = []
    status = {}
    monkeypatch.setattr(processing_service, "ProcessingService", FakeService)
    monkeypatch.setattr(recon_request, "league_game", lambda config, league: SimpleNamespace(
        runnable=True, request_status=status.get(league.full_id, "success")))
    monkeypatch.setattr(processing_service, "_rerun", False)
    return status


@pytest.mark.asyncio
async def test_request_then_one_planetary_for_the_leagues_asked(db_session, fake):
    bre = make(db_session, "015", "B", recon_request=True)
    fe = make(db_session, "015", "F", recon_request=True)
    make(db_session, "016", "B")
    assert await recon_request.run_due(db_session, {}) == ["015B", "015F"]
    service = FakeService.made[0]
    assert service.dosemu_runner.run_request_command.await_count == 2
    service.process_batch.assert_awaited_once_with(also=(("BRE", "015"), ("FE", "015")))
    assert bre.recon_requested_at is not None and fe.recon_requested_at is not None
    # And not again until the period has gone by.
    assert await recon_request.run_due(db_session, {}) == []


@pytest.mark.asyncio
async def test_a_failed_request_waits_a_period_and_runs_no_planetary(db_session, fake):
    league = make(db_session, "015", "B", recon_request=True)
    fake["015B"] = "error"
    assert await recon_request.run_due(db_session, {}) == []
    FakeService.made[0].process_batch.assert_not_awaited()
    assert league.recon_requested_at is not None
    assert not recon_request.due(league, league.recon_requested_at + timedelta(minutes=359))


@pytest.mark.asyncio
async def test_a_busy_lock_leaves_it_due(db_session, fake, monkeypatch):
    from backend.services.game_reset import perform
    league = make(db_session, "015", "B", recon_request=True)
    monkeypatch.setattr(perform, "_take_lock", AsyncMock(return_value=False))
    assert await recon_request.run_due(db_session, {}) == []
    assert league.recon_requested_at is None


@pytest.mark.asyncio
async def test_an_upload_during_the_run_is_processed_after(db_session, fake, monkeypatch):
    make(db_session, "015", "B", recon_request=True)
    monkeypatch.setattr(processing_service, "_rerun", True)
    started = []
    monkeypatch.setattr(processing_service, "trigger_processing", lambda: started.append(1))
    await recon_request.run_due(db_session, {})
    assert started == [1]


@pytest.mark.asyncio
async def test_the_lock_is_released(db_session, fake):
    make(db_session, "015", "B", recon_request=True)
    await recon_request.run_due(db_session, {})
    assert processing_service._processing_lock.acquire(blocking=False)
    processing_service._processing_lock.release()


# ── sent now, by hand (#265) ──────────────────────────────────────────────
@pytest.mark.asyncio
async def test_sending_now_leaves_the_timer_alone(db_session, fake):
    last = NOW - timedelta(minutes=10)
    league = make(db_session, "015", "F", recon_request=True, recon_requested_at=last)
    assert await recon_request.send_one(db_session, league, {})
    service = FakeService.made[0]
    service.dosemu_runner.run_request_command.assert_awaited_once()
    service.process_batch.assert_awaited_once_with(also=(("FE", "015"),))
    assert league.recon_requested_at == last
    assert processing_service._processing_lock.acquire(blocking=False)
    processing_service._processing_lock.release()


@pytest.mark.asyncio
async def test_sending_now_works_with_the_timer_off(db_session, fake):
    league = make(db_session, "015", "B")
    assert await recon_request.send_one(db_session, league, {})
    assert league.recon_requested_at is None


@pytest.mark.asyncio
async def test_a_failed_request_now_runs_no_planetary(db_session, fake):
    league = make(db_session, "015", "B")
    fake["015B"] = "error"
    assert not await recon_request.send_one(db_session, league, {})
    FakeService.made[0].process_batch.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_busy_lock_sends_nothing_now(db_session, fake, monkeypatch):
    from backend.services.game_reset import perform
    league = make(db_session, "015", "B")
    monkeypatch.setattr(perform, "_take_lock", AsyncMock(return_value=False))
    assert not await recon_request.send_one(db_session, league, {})
    assert FakeService.made == []


def test_the_game_command():
    from backend.services.games import game_for_letter
    assert game_for_letter("B").command("request") == "BRE.EXE REQUEST"
    assert game_for_letter("F").command("request") == "FE.EXE REQUEST"


# ── the setting ───────────────────────────────────────────────────────────
@pytest.fixture
def db_session():
    """One connection for every thread: the API runs in TestClient's thread,
    and each new connection to sqlite :memory: is an empty database."""
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from sqlalchemy.pool import StaticPool
    from backend.models.database import Base

    engine = create_engine("sqlite://", connect_args={"check_same_thread": False},
                           poolclass=StaticPool)
    Base.metadata.create_all(bind=engine)
    session = sessionmaker(bind=engine)()
    yield session
    session.close()
    engine.dispose()


@pytest.fixture
def api(db_session):
    from main import app, management_app
    from backend.core.database import get_db
    from backend.core.security import get_current_user
    from backend.models.database import SysopUser

    admin = SysopUser(username="admin", hashed_password="x", is_superuser=True)
    db_session.add(admin)
    db_session.commit()
    saved = {a: dict(a.dependency_overrides) for a in (app, management_app)}
    for a in (app, management_app):
        a.dependency_overrides[get_db] = lambda: db_session
        a.dependency_overrides[get_current_user] = lambda: admin
    yield TestClient(app, base_url="https://testserver")
    for a in (app, management_app):
        a.dependency_overrides.clear()
        a.dependency_overrides.update(saved[a])


def test_setting_it_on_a_league(api, db_session):
    league = make(db_session, "015", "F", is_active=False)
    url = f"/management/api/v1/leagues/{league.id}"
    r = api.put(url, json={"recon_request": True, "recon_request_minutes": 240})
    assert r.status_code == 200, r.text
    assert (r.json()["recon_request"], r.json()["recon_request_minutes"]) == (True, 240)
    got = api.get(url).json()
    assert (got["recon_request"], got["recon_request_minutes"], got["recon_requested_at"]) == \
        (True, 240, None)


def test_off_by_default_at_six_hours(api, db_session):
    league = make(db_session, "015", "B", is_active=False)
    got = api.get(f"/management/api/v1/leagues/{league.id}").json()
    assert (got["recon_request"], got["recon_request_minutes"]) == (False, 360)


def test_ib_and_silly_periods_are_refused(api, db_session):
    ib = make(db_session, "015", "I", is_active=False)
    bre = make(db_session, "016", "B", is_active=False)
    assert api.put(f"/management/api/v1/leagues/{ib.id}",
                   json={"recon_request": True}).status_code == 400
    for minutes in (0, recon_request.MIN_MINUTES - 1, recon_request.MAX_MINUTES + 1):
        assert api.put(f"/management/api/v1/leagues/{bre.id}",
                       json={"recon_request_minutes": minutes}).status_code == 422


def test_send_now_through_the_api(api, db_session, monkeypatch):
    bre = make(db_session, "015", "B")
    ib = make(db_session, "015", "I")
    monkeypatch.setattr(recon_request, "league_game", lambda config, league: SimpleNamespace(
        runnable=True))
    queued = []
    monkeypatch.setattr(recon_request, "schedule_now",
                        lambda league, config: queued.append(league.full_id))
    url = "/management/api/v1/leagues/{}/recon-request"
    r = api.post(url.format(bre.id))
    assert r.status_code == 202, r.text
    assert queued == ["015B"]
    assert api.post(url.format(ib.id)).status_code == 400
    assert api.post(url.format(9999)).status_code == 404
    # One at a time per league.
    monkeypatch.setattr(recon_request, "_now_pending", {bre.id})
    assert api.post(url.format(bre.id)).status_code == 409


def test_send_now_needs_a_runnable_game(api, db_session, monkeypatch):
    bre = make(db_session, "015", "B")
    monkeypatch.setattr(recon_request, "league_game", lambda config, league: SimpleNamespace(
        runnable=False))
    r = api.post(f"/management/api/v1/leagues/{bre.id}/recon-request")
    assert r.status_code == 409
