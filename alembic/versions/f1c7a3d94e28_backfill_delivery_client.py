"""backfill packets.dest_client_id on deliveries still waiting

Since #409 a board can only list and download the rows made for it
(packets.dest_client_id), so a board index that changes hands doesn't hand
over the last holder's queued mail. Rows made before then mostly carry no
client. Each one not yet downloaded is given the client that holds its
board now, as long as that member joined before the row was made: what it
would have been served anyway, less what was queued for someone else.
Downloaded rows are history and are left alone.

Revision ID: f1c7a3d94e28
Revises: e8b3f6a1d205
Create Date: 2027-01-01 05:00:00.000000

"""
import sqlalchemy as sa
from alembic import op


# revision identifiers, used by Alembic.
revision = "f1c7a3d94e28"
down_revision = "e8b3f6a1d205"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    members = bind.execute(sa.text(
        "SELECT league_id, bbs_index, client_id, joined_at FROM league_memberships "
        "WHERE is_active = 1 AND bbs_index IS NOT NULL")).fetchall()
    holder = {(m.league_id, format(m.bbs_index, "02X")): (m.client_id, m.joined_at)
              for m in members}
    waiting = bind.execute(sa.text(
        "SELECT id, league_id, dest_bbs_index, uploaded_at FROM packets "
        "WHERE dest_client_id IS NULL AND downloaded_at IS NULL "
        "AND (is_downloaded = 0 OR is_downloaded IS NULL)")).fetchall()
    for row in waiting:
        found = holder.get((row.league_id, (row.dest_bbs_index or "").upper()))
        if found is None:
            continue
        client_id, joined_at = found
        if joined_at is not None and row.uploaded_at is not None \
                and str(joined_at) > str(row.uploaded_at):
            continue          # queued before this member held the board
        bind.execute(sa.text("UPDATE packets SET dest_client_id = :c WHERE id = :i"),
                     {"c": client_id, "i": row.id})


def downgrade() -> None:
    pass    # the clients it filled in are right; nothing to undo
