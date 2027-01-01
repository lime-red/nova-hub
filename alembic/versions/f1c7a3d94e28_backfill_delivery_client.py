"""backfill packets.dest_client_id on deliveries still waiting

Since #409 a board can only list and download the rows made for it
(packets.dest_client_id), so a board index that changes hands doesn't hand
over the last holder's queued mail. Rows made before then carry no client,
and the hub kept no record of who held an index when. So a waiting row is
given its board's holder now only where the packets themselves show that
holder had the board when the row was made: the last upload from that board
at or before the row was the holder's own (uploads record their client since
December 2026). Nothing since may say the board changed hands: the holder sent
from no other board of the league after that upload, and no other client sent
from this board after it (#416 F1). A row with a holder but no such evidence is quarantined
(has_error, with the reason): no one can collect it, and retention lets it
go. Rows with no holder are left as they are; no one can collect those
either. Downloaded rows are history and are left alone (#416 F1).

Revision ID: f1c7a3d94e28
Revises: b5e2d8c41f73
Create Date: 2027-01-01 05:00:00.000000

"""
import bisect

import sqlalchemy as sa
from alembic import op


# revision identifiers, used by Alembic.
revision = "f1c7a3d94e28"
down_revision = "b5e2d8c41f73"
branch_labels = None
depends_on = None

OWNER_UNKNOWN = "delivery owner unknown: made before #409 recorded it"


def _evidence(bind):
    """Who sent from each board, and when, oldest first:
    (league id, board hex) -> ([upload times], [uploading clients]), and
    (league id, client) -> [(upload time, board hex)]."""
    by_board: dict = {}
    by_client: dict = {}
    for r in bind.execute(sa.text(
            "SELECT league_id, source_bbs_index, source_client_id, uploaded_at FROM packets "
            "WHERE source_client_id IS NOT NULL AND uploaded_at IS NOT NULL "
            "ORDER BY uploaded_at, id")):
        board = (r.source_bbs_index or "").upper()
        times, clients = by_board.setdefault((r.league_id, board), ([], []))
        times.append(str(r.uploaded_at))
        clients.append(r.source_client_id)
        by_client.setdefault((r.league_id, r.source_client_id), []).append(
            (str(r.uploaded_at), board))
    return by_board, by_client


def _proved(row, board, client_id, by_board, by_client) -> bool:
    """The last upload from `board` at or before the row was `client_id`'s,
    and `client_id` sent from no other board between it and the row."""
    at_row = str(row.uploaded_at)
    times, clients = by_board.get(board, ([], []))
    at = bisect.bisect_right(times, at_row)
    if at == 0 or clients[at - 1] != client_id:
        return False
    # ... and nothing since says the board changed hands: the holder sent
    # from no other board after that upload, and no one else sent from this
    # board after it either, up to now (#416 F1, re-review 2).
    since = times[at - 1]
    if any(since < t and b != board[1]
           for t, b in by_client.get((board[0], client_id), ())):
        return False
    return all(c == client_id for c in clients[at:])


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
        "AND (is_downloaded = 0 OR is_downloaded IS NULL) "
        "AND (has_error = 0 OR has_error IS NULL)")).fetchall()
    if not waiting:
        return
    by_board, by_client = _evidence(bind)
    for row in waiting:
        board = (row.league_id, (row.dest_bbs_index or "").upper())
        found = holder.get(board)
        if found is None:
            continue          # no one holds the board: no one can collect it
        client_id, joined_at = found
        proved = (row.uploaded_at is not None
                  and not (joined_at is not None and str(joined_at) > str(row.uploaded_at))
                  and _proved(row, board, client_id, by_board, by_client))
        if proved:
            bind.execute(sa.text("UPDATE packets SET dest_client_id = :c WHERE id = :i"),
                         {"c": client_id, "i": row.id})
        else:
            bind.execute(sa.text("UPDATE packets SET has_error = 1, error_message = :m "
                                 "WHERE id = :i"), {"m": OWNER_UNKNOWN, "i": row.id})


def downgrade() -> None:
    pass    # the owners it proved are right, and a quarantine is only a flag
