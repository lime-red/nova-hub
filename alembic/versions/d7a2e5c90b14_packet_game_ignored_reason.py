"""packet game_ignored_reason

One nullable column on packets: why the hub's own Immortal Barons refused a
packet, in its words (#407). Nullable, so SQLite adds it without rewriting
the table.

Revision ID: d7a2e5c90b14
Revises: c4f1a9e27b63
Create Date: 2027-01-01 02:00:00.000000

"""
import sqlalchemy as sa
from alembic import op


# revision identifiers, used by Alembic.
revision = "d7a2e5c90b14"
down_revision = "c4f1a9e27b63"
branch_labels = None
depends_on = None


def _have() -> set:
    return {c["name"] for c in sa.inspect(op.get_bind()).get_columns("packets")}


def upgrade() -> None:
    if "game_ignored_reason" not in _have():
        op.add_column("packets", sa.Column("game_ignored_reason", sa.Text(), nullable=True))


def downgrade() -> None:
    if "game_ignored_reason" in _have():
        op.execute("ALTER TABLE packets DROP COLUMN game_ignored_reason")
