"""leagues: the hub's timed recon request for BRE and FE (#185)

- leagues.recon_request: whether the hub's game runs REQUEST on a timer.
- leagues.recon_request_minutes: how often, default 360.
- leagues.recon_requested_at: the last one, so a restart does not send early.

Revision ID: b3f9e2a71c58
Revises: d8a2f4b61c37
Create Date: 2026-12-12 03:00:00.000000

"""
import sqlalchemy as sa
from alembic import op


# revision identifiers, used by Alembic.
revision = "b3f9e2a71c58"
down_revision = "d8a2f4b61c37"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("leagues") as batch_op:
        batch_op.add_column(sa.Column("recon_request", sa.Boolean(), nullable=False,
                                      server_default="0"))
        batch_op.add_column(sa.Column("recon_request_minutes", sa.Integer(), nullable=False,
                                      server_default="360"))
        batch_op.add_column(sa.Column("recon_requested_at", sa.DateTime(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("leagues") as batch_op:
        batch_op.drop_column("recon_requested_at")
        batch_op.drop_column("recon_request_minutes")
        batch_op.drop_column("recon_request")
