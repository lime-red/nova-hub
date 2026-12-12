"""Is the database at the schema this code expects? Checked at startup (#247).

The hub does not migrate itself (deploy.sh runs `alembic upgrade head`), so a
checkout pulled without a deploy, and then restarted, runs code against an
older schema. Nothing fails until a page touches a new table or column, and
then it is a 500 on that page alone. On dev, 2026-12-12, that was every league
page (`no such table: processing_run_leagues`).

- **behind**: the database's revision is an ancestor of the code's head. The
  hub refuses to start and says to run the migration.
- **ahead**: the database has a revision this code does not know, e.g. after
  rolling back to an older tag. Logged as an error, but the hub starts: the
  older code usually works on the newer schema, and a rollback must not be
  locked out.
- **unversioned**: no alembic_version table. The hub never creates its own
  tables (migrations do, and reset_database.py stamps what it makes), so this
  is nearly always [database] path pointing somewhere new, where SQLite has
  just made an empty file. The hub refuses to start.

If the check itself fails (an unreadable database, the migrations missing),
the hub refuses to start too: it could not serve from either.
"""
from dataclasses import dataclass
from pathlib import Path
from typing import Optional, Tuple

from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory

ROOT = Path(__file__).resolve().parent.parent.parent


@dataclass
class SchemaState:
    status: str                  # "current", "behind", "ahead" or "unversioned"
    database: Tuple[str, ...]    # the database's revision(s)
    code: Tuple[str, ...]        # the code's head(s)

    def message(self) -> Optional[str]:
        db = ", ".join(self.database) or "none"
        code = ", ".join(self.code)
        if self.status == "behind":
            return (f"the database is at revision {db} but this code needs {code}: "
                    f"run `.venv/bin/alembic upgrade head` (deploy.sh does), then start again")
        if self.status == "ahead":
            return (f"the database is at revision {db}, which this code does not know "
                    f"(its head is {code}); it was migrated by newer code")
        if self.status == "unversioned":
            return ("the database has no alembic_version table: check [database] path "
                    "(SQLite makes an empty file at a wrong one). A database built some "
                    "other way that really is at head can be marked so with "
                    "`.venv/bin/alembic stamp head`")
        return None


def _config(root: Path) -> Config:
    cfg = Config(str(root / "alembic.ini"))
    # Absolute, so it works whatever the working directory.
    cfg.set_main_option("script_location", str(root / "alembic"))
    return cfg


def stamp_head(engine, root: Path = ROOT) -> None:
    """Mark a database built by Base.metadata.create_all as at the code's head,
    as `alembic stamp head` would, so a hub will start on it. For databases
    built that way on purpose (the live rig); never for a real hub's."""
    script = ScriptDirectory.from_config(_config(root))
    with engine.begin() as conn:
        MigrationContext.configure(conn).stamp(script, "head")


def check(engine, root: Path = ROOT) -> SchemaState:
    cfg = _config(root)
    script = ScriptDirectory.from_config(cfg)
    code = tuple(sorted(script.get_heads()))
    with engine.connect() as conn:
        context = MigrationContext.configure(conn)
        if not engine.dialect.has_table(conn, context.version_table):
            return SchemaState("unversioned", (), code)
        database = tuple(sorted(context.get_current_heads()))
    if database == code:
        return SchemaState("current", database, code)
    known = {r.revision for r in script.walk_revisions()}
    if all(r in known for r in database):
        return SchemaState("behind", database, code)
    return SchemaState("ahead", database, code)


def startup_verdict(engine, root: Path = ROOT) -> Tuple[bool, Optional[str]]:
    """(may the hub start, what to log). Fails closed: only a database at
    the code's head, or ahead of it, may start."""
    try:
        state = check(engine, root)
    except Exception as e:
        return False, f"could not check the database schema: {e!r}"
    if state.status in ("behind", "unversioned"):
        return False, state.message()
    return True, state.message()

