"""console session generation and revoked sessions

sysop_users.session_generation: every console session carries it, and
changing it ends them all (a new password, a provider identity replaced or
removed, a rename, a disable). Nullable: accounts from before keep null,
matching the tokens they already hold, until it first changes (#411).

revoked_sessions: sessions that were logged out, refused until they would
have run out anyway, so a renewal in flight can't bring one back (#411).

Revision ID: e8b3f6a1d205
Revises: d7a2e5c90b14
Create Date: 2027-01-01 04:30:00.000000

"""
import sqlalchemy as sa
from alembic import op


# revision identifiers, used by Alembic.
revision = "e8b3f6a1d205"
down_revision = "d7a2e5c90b14"
branch_labels = None
depends_on = None


def _inspector():
    return sa.inspect(op.get_bind())


def upgrade() -> None:
    if "session_generation" not in {c["name"] for c in _inspector().get_columns("sysop_users")}:
        op.add_column("sysop_users",
                      sa.Column("session_generation", sa.String(64), nullable=True))
    if "revoked_sessions" not in _inspector().get_table_names():
        op.create_table(
            "revoked_sessions",
            sa.Column("sid", sa.String(64), primary_key=True),
            sa.Column("expires_at", sa.DateTime(), nullable=False),
        )
        op.create_index("ix_revoked_sessions_expires_at", "revoked_sessions", ["expires_at"])


def downgrade() -> None:
    if "revoked_sessions" in _inspector().get_table_names():
        op.drop_index("ix_revoked_sessions_expires_at", table_name="revoked_sessions")
        op.drop_table("revoked_sessions")
    if "session_generation" in {c["name"] for c in _inspector().get_columns("sysop_users")}:
        op.execute("ALTER TABLE sysop_users DROP COLUMN session_generation")
