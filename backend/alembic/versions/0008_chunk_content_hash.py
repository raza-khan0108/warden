"""chunks.content_hash: sha256(embed input + embedding model) for chunk-level vector reuse

Existing rows keep NULL (no backfill): the next time their document is re-embedded they are
embedded once and get a hash from then on. NULL never matches, so nothing is reused wrongly.

Revision ID: 0008
Revises: 0007
"""
import sqlalchemy as sa

from alembic import op

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("chunks", sa.Column("content_hash", sa.String(), nullable=True))
    op.create_index("ix_chunks_org_content_hash", "chunks", ["org_id", "content_hash"])


def downgrade() -> None:
    op.drop_index("ix_chunks_org_content_hash", table_name="chunks")
    op.drop_column("chunks", "content_hash")
