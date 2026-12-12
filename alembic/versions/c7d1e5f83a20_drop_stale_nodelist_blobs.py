"""packets: drop the stale file_data blobs on nodelist rows (#245)

Nodelists are served from nova-data/nodelists. publish_nodelist reused a
board's row without clearing the blob it held from before that, so on prod
six rows carried an old hand-made nodelist (215 bytes, `1 HOST 2 3 4`) under
the current file's size and checksum. Nothing downloads the blob; anything
reading it got the wrong nodelist.

Revision ID: c7d1e5f83a20
Revises: b3f9e2a71c58
Create Date: 2026-12-12 03:10:00.000000

"""
from alembic import op


# revision identifiers, used by Alembic.
revision = "c7d1e5f83a20"
down_revision = "b3f9e2a71c58"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        UPDATE packets SET file_data = NULL
        WHERE source_bbs_index = '00' AND file_data IS NOT NULL
          AND (upper(filename) LIKE 'BRNODES.%' OR upper(filename) LIKE 'FENODES.%'
               OR upper(filename) LIKE 'IBNODES.%')
    """)


def downgrade() -> None:
    # The blobs were wrong; there is nothing to put back.
    pass
