"""The startup check: is the database at the code's schema? (#247)"""
import os
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, text

from backend.core.schema_check import check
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
