"""packet game_ignored

Three nullable columns on packets for a file the hub's own BRE or FE threw away
as a duplicate (#402): the run that found it, the file read in its place, and
what it held. SQLite adds a nullable column without rewriting the table, so
this is quick on prod's packets.

Revision ID: c4f1a9e27b63
Revises: e9c4b7a2d815
Create Date: 2027-01-01 00:00:00.000000

"""
import sqlalchemy as sa
from alembic import op


# revision identifiers, used by Alembic.
revision = "c4f1a9e27b63"
down_revision = "e9c4b7a2d815"
branch_labels = None
depends_on = None

COLUMNS = (
    ("game_ignored_run_id", sa.Integer()),
    ("game_duplicate_of", sa.String(length=50)),
    ("game_ignored_records", sa.Text()),
)


def _have() -> set:
    return {c["name"] for c in sa.inspect(op.get_bind()).get_columns("packets")}


def upgrade() -> None:
    for name, kind in COLUMNS:
        if name not in _have():
            op.add_column("packets", sa.Column(name, kind, nullable=True))


def downgrade() -> None:
    # SQLite 3.35 and later drop a column in place; batch mode would copy
    # the whole table.
    for name, _ in reversed(COLUMNS):
        if name in _have():
            op.execute(f"ALTER TABLE packets DROP COLUMN {name}")
