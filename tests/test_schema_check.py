"""The startup check: is the database at the code's schema? (#247)"""
import os
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, text

from backend.core.schema_check import check, stamp_head, startup_verdict
from backend.models.database import Base

REPO = Path(__file__).resolve().parent.parent


def _upgrade(db_path, target, monkeypatch):
    monkeypatch.setenv("NOVA_HUB_DB_URL", f"sqlite:///{db_path}")
    cfg = Config(str(REPO / "alembic.ini"))
    cfg.set_main_option("script_location", str(REPO / "alembic"))
    command.upgrade(cfg, target)
    return cfg


def test_a_migrated_database_is_current(tmp_path, monkeypatch):
    _upgrade(tmp_path / "db", "head", monkeypatch)
    state = check(create_engine(f"sqlite:///{tmp_path / 'db'}"))
    assert state.status == "current" and state.message() is None


def test_one_migration_short_is_behind(tmp_path, monkeypatch):
    cfg = _upgrade(tmp_path / "db", "head", monkeypatch)
    command.downgrade(cfg, "-1")
    state = check(create_engine(f"sqlite:///{tmp_path / 'db'}"))
    assert state.status == "behind"
    assert "alembic upgrade head" in state.message()


def test_a_revision_the_code_does_not_know_is_ahead(tmp_path, monkeypatch):
    _upgrade(tmp_path / "db", "head", monkeypatch)
    engine = create_engine(f"sqlite:///{tmp_path / 'db'}")
    with engine.begin() as conn:
        conn.execute(text("UPDATE alembic_version SET version_num = 'f00dfeedbeef'"))
    assert check(engine).status == "ahead"


def test_a_create_all_database_is_unversioned(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'db'}")
    Base.metadata.create_all(engine)
    assert check(engine).status == "unversioned"


def test_the_check_does_not_depend_on_the_working_directory(tmp_path, monkeypatch):
    _upgrade(tmp_path / "db", "head", monkeypatch)
    monkeypatch.chdir(tmp_path)
    assert check(create_engine(f"sqlite:///{tmp_path / 'db'}")).status == "current"


# ── what startup does with it ─────────────────────────────────────────────
def test_current_starts_quietly(tmp_path, monkeypatch):
    _upgrade(tmp_path / "db", "head", monkeypatch)
    assert startup_verdict(create_engine(f"sqlite:///{tmp_path / 'db'}")) == (True, None)


def test_behind_is_refused(tmp_path, monkeypatch):
    cfg = _upgrade(tmp_path / "db", "head", monkeypatch)
    command.downgrade(cfg, "-1")
    ok, why = startup_verdict(create_engine(f"sqlite:///{tmp_path / 'db'}"))
    assert not ok and "alembic upgrade head" in why


def test_ahead_starts_with_an_error_logged(tmp_path, monkeypatch):
    _upgrade(tmp_path / "db", "head", monkeypatch)
    engine = create_engine(f"sqlite:///{tmp_path / 'db'}")
    with engine.begin() as conn:
        conn.execute(text("UPDATE alembic_version SET version_num = 'f00dfeedbeef'"))
    ok, why = startup_verdict(engine)
    assert ok and "does not know" in why


def test_a_wrong_database_path_is_refused(tmp_path):
    # SQLite makes an empty file at a path that isn't there.
    ok, why = startup_verdict(create_engine(f"sqlite:///{tmp_path / 'typo.db'}"))
    assert not ok and "[database] path" in why


def test_a_check_that_cannot_run_is_refused(tmp_path):
    ok, why = startup_verdict(create_engine(f"sqlite:///{tmp_path / 'db'}"),
                              root=tmp_path / "no-repo-here")
    assert not ok and "could not check" in why


def test_a_create_all_database_stamped_at_head_may_start(tmp_path):
    # What the live rig does (tests/live/rig/hub.py) before starting a real hub.
    from backend.models.database import Base
    engine = create_engine(f"sqlite:///{tmp_path / 'db'}")
    Base.metadata.create_all(bind=engine)
    stamp_head(engine)
    assert check(engine).status == "current"
    assert startup_verdict(engine) == (True, None)
