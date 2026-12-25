"""leagues: mark a league as a test league (#291)

- leagues.is_test: a league that is for testing, not for the public. It can
  still be applied for; the join form labels it "Test" and lists it after the
  public ones. Every existing league starts public: the admin marks the test
  ones by hand.

Revision ID: b5d2e8f41c93
Revises: a4e7c19d2b56
Create Date: 2026-12-25 12:00:00.000000

"""
import sqlalchemy as sa
from alembic import op


# revision identifiers, used by Alembic.
revision = "b5d2e8f41c93"
down_revision = "a4e7c19d2b56"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("leagues") as batch_op:
        batch_op.add_column(sa.Column("is_test", sa.Boolean(), nullable=False,
                                      server_default="0"))


def downgrade() -> None:
    with op.batch_alter_table("leagues") as batch_op:
        batch_op.drop_column("is_test")
