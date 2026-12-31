"""status lookup indexes

Three indexes for the client list, which took 30 s on prod (#363). It runs, per
client, the queries that need them:

- ix_processing_run_files_league_type: (league_id, file_type), a league's newest
  BBSINFO and ROUTEINFO. Without it each lookup walked the league's every file
  through ix_processing_run_files_league_id: 1.7 s a time on prod.
- ix_packets_league_source_uploaded and ix_packets_league_dest_uploaded: a
  board's packets by time, both ways: the 24-hour counts and its last packet.
  Without them each count read every row a board sent or was sent in a day,
  and the last packet sorted them all: about 4 s a client on prod.

Each is created only if missing, as in c5e1a7d39f24, so an index made by hand
on prod to end an incident doesn't stop the upgrade. Then a bounded ANALYZE.

Revision ID: e9c4b7a2d815
Revises: b5d2e8f41c93
Create Date: 2026-12-31 06:00:00.000000

"""
import sqlalchemy as sa
from alembic import op


# revision identifiers, used by Alembic.
revision = "e9c4b7a2d815"
down_revision = "b5d2e8f41c93"
branch_labels = None
depends_on = None

INDEXES = (
    ("ix_processing_run_files_league_type", "processing_run_files", ["league_id", "file_type"]),
    ("ix_packets_league_source_uploaded", "packets",
     ["league_id", "source_bbs_index", "uploaded_at"]),
    ("ix_packets_league_dest_uploaded", "packets", ["league_id", "dest_bbs_index", "uploaded_at"]),
)


def _have(table: str) -> set:
    return {i["name"] for i in sa.inspect(op.get_bind()).get_indexes(table)}


def upgrade() -> None:
    for name, table, columns in INDEXES:
        if name not in _have(table):
            op.create_index(name, table, columns)
    if op.get_bind().dialect.name == "sqlite":
        op.execute("PRAGMA analysis_limit=1000")
        op.execute("ANALYZE")


def downgrade() -> None:
    for name, table, _ in reversed(INDEXES):
        if name in _have(table):
            op.drop_index(name, table_name=table)
