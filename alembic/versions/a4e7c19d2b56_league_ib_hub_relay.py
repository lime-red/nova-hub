"""leagues: write the hub's IB roster line as "1 RELAY" (#243)

- leagues.ib_hub_relay: Immortal Barons only. The hub's own board has no
  players; with this on, the roster marks it RELAY (IB v0.3.0), so players see
  it only in Travel Times. Existing leagues start off, since realms already on
  the hub's board could no longer be played; the model turns it on for a new
  IB league.

Revision ID: a4e7c19d2b56
Revises: c7d1e5f83a20
Create Date: 2026-12-16 21:00:00.000000

"""
import sqlalchemy as sa
from alembic import op


# revision identifiers, used by Alembic.
revision = "a4e7c19d2b56"
down_revision = "c7d1e5f83a20"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("leagues") as batch_op:
        batch_op.add_column(sa.Column("ib_hub_relay", sa.Boolean(), nullable=False,
                                      server_default="0"))


def downgrade() -> None:
    with op.batch_alter_table("leagues") as batch_op:
        batch_op.drop_column("ib_hub_relay")
