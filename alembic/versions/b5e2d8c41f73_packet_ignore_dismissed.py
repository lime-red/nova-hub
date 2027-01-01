"""packet game_ignore_dismissed_at / _by

Two nullable columns on packets: when an admin dismissed the hub game's
duplicate or refusal mark from Member Status, and who (#417). Nullable, so
SQLite adds them without rewriting the table.

Revision ID: b5e2d8c41f73
Revises: e8b3f6a1d205
Create Date: 2027-01-01 05:40:00.000000

"""
import sqlalchemy as sa
from alembic import op


# revision identifiers, used by Alembic.
revision = "b5e2d8c41f73"
down_revision = "e8b3f6a1d205"
branch_labels = None
depends_on = None

COLUMNS = (("game_ignore_dismissed_at", sa.DateTime()),
           ("game_ignore_dismissed_by", sa.String(50)))


def _have() -> set:
    return {c["name"] for c in sa.inspect(op.get_bind()).get_columns("packets")}


def upgrade() -> None:
    have = _have()
    for name, kind in COLUMNS:
        if name not in have:
            op.add_column("packets", sa.Column(name, kind, nullable=True))


def downgrade() -> None:
    have = _have()
    for name, _ in reversed(COLUMNS):
        if name in have:
            op.execute(f"ALTER TABLE packets DROP COLUMN {name}")
