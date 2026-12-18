"""The per-league setting that writes the hub's IB roster line as "1 RELAY" (#243)."""
import pytest
from fastapi.testclient import TestClient

from backend.models.database import GameImage, League, LeagueGame


@pytest.fixture
def db_session():
    """One connection for every thread: the API runs in TestClient's thread."""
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
def api(db_session, monkeypatch):
    from main import app, management_app
    from backend.api.management import leagues as leagues_api
    from backend.core.database import get_db
    from backend.core.security import get_current_user
    from backend.models.database import SysopUser

    regenerated = []
    monkeypatch.setattr(leagues_api, "_regenerate_nodelist",
                        lambda db, league: regenerated.append(league.full_id))
    admin = SysopUser(username="admin", hashed_password="x", is_superuser=True)
    db_session.add(admin)
    db_session.commit()
    saved = {a: dict(a.dependency_overrides) for a in (app, management_app)}
    for a in (app, management_app):
        a.dependency_overrides[get_db] = lambda: db_session
        a.dependency_overrides[get_current_user] = lambda: admin
    client = TestClient(app, base_url="https://testserver")
    client.regenerated = regenerated
    yield client
    for a in (app, management_app):
        a.dependency_overrides.clear()
        a.dependency_overrides.update(saved[a])


def league(db, game="I", version=None, number="902"):
    lg = League(league_id=number, game_type=game, name=f"{number}{game}", is_active=False)
    db.add(lg)
    db.flush()
    image = None
    if version is not None:
        image = GameImage(game_type=game, version=version, dirname=f"ib-{version}-{number}",
                          manifest_sha256="0" * 64)
        db.add(image)
        db.flush()
    db.add(LeagueGame(league_id=lg.id, folder=f"{game}{number}",
                      image_id=image.id if image else None))
    db.commit()
    return lg


def put(api, lg, on):
    return api.put(f"/management/api/v1/leagues/{lg.id}", json={"ib_hub_relay": on})


def test_on_by_default_for_a_new_ib_league_only(api, db_session):
    ib = league(db_session, version="v0.3.0")
    bre = league(db_session, game="B", version="1", number="903")
    assert ib.ib_hub_relay is True and bre.ib_hub_relay is False
    assert api.get(f"/management/api/v1/leagues/{ib.id}").json()["ib_hub_relay"] is True


def test_an_explicit_setting_wins_over_the_default(db_session):
    lg = League(league_id="904", game_type="I", name="904I", ib_hub_relay=False)
    db_session.add(lg)
    db_session.commit()
    assert lg.ib_hub_relay is False


@pytest.mark.parametrize("version", ["v0.2.9", "v0.3.0", None])
def test_any_hub_version_can_relay_and_a_change_rewrites_the_roster(api, db_session, version):
    lg = league(db_session, version=version)
    r = put(api, lg, False)
    assert r.status_code == 200, r.text
    assert r.json()["ib_hub_relay"] is False
    assert api.regenerated == ["902I"]
    # Unchanged: no new roster.
    assert put(api, lg, False).status_code == 200 and api.regenerated == ["902I"]
    assert put(api, lg, True).json()["ib_hub_relay"] is True
    assert api.regenerated == ["902I", "902I"]


def test_ib_only(api, db_session):
    assert put(api, league(db_session, game="B", version="1"), True).status_code == 400


# ── realms on the hub's own board ─────────────────────────────────────────
def write_world(folder, empires):
    import json
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "world.json").write_text(json.dumps({"Empires": empires}))


def test_players_are_living_realms_with_an_owner(tmp_path):
    from backend.services.ib_hub_game import players
    write_world(tmp_path, [
        {"Name": "Avalon", "Owner": "lime", "Alive": True},
        {"Name": "Husk", "Owner": "gone", "Alive": False},
        {"Name": "Robot", "Owner": "", "Alive": True},
    ])
    assert players(tmp_path) == ["Avalon"]
    assert players(tmp_path / "nowhere") == []


def test_the_league_page_names_the_hubs_realms(api, db_session, tmp_path, monkeypatch):
    from backend.services.providers import immortal_barons
    lg = league(db_session, version="v0.3.0")
    write_world(tmp_path, [{"Name": "Avalon", "Owner": "lime", "Alive": True}])
    monkeypatch.setattr(immortal_barons.ImmortalBaronsProvider, "_paths",
                        staticmethod(lambda config, league: (tmp_path,)))
    got = api.get(f"/management/api/v1/leagues/{lg.id}").json()
    assert got["ib_hub_players"] == ["Avalon"]


def test_no_realms_found_means_no_names(api, db_session):
    lg = league(db_session, version="v0.3.0")
    assert api.get(f"/management/api/v1/leagues/{lg.id}").json()["ib_hub_players"] == []
