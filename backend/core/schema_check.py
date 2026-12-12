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
- **unversioned**: no alembic_version table, a database made by create_all
  (tests, a hand-made one). Logged, and the hub starts.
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
            return "the database has no alembic_version table, so its schema can't be checked"
        return None


def check(engine, root: Path = ROOT) -> SchemaState:
    cfg = Config(str(root / "alembic.ini"))
    # Absolute, so the check works whatever the working directory.
    cfg.set_main_option("script_location", str(root / "alembic"))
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
