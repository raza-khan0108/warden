"""resize chunks.embedding vector(1024) -> vector(768) (local jina embeddings)

Existing vectors cannot be cast between dimensions, so embeddings and embedding_model are set
to NULL; the ingest staleness check treats a NULL model as stale and re-embeds on next run.

Revision ID: 0005
Revises: 0004
"""
from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def _resize(dim: int) -> None:
    op.execute("DROP INDEX IF EXISTS ix_chunks_embedding_hnsw")
    op.execute("UPDATE chunks SET embedding = NULL, embedding_model = NULL")
    op.execute(f"ALTER TABLE chunks ALTER COLUMN embedding TYPE vector({dim})")
    op.execute(
        "CREATE INDEX ix_chunks_embedding_hnsw ON chunks USING hnsw (embedding vector_cosine_ops)"
    )


def upgrade() -> None:
    _resize(768)


def downgrade() -> None:
    _resize(1024)
