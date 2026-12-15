"""ingestion_jobs.dedupe_key: atomic webhook dedupe (unique per repository + delivery id)

Revision ID: 0014
Revises: 0013
"""
import sqlalchemy as sa

from alembic import op

revision = "0014"
down_revision = "0013"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("ingestion_jobs", sa.Column("dedupe_key", sa.Text(), nullable=True))
    op.create_index(
        "uq_ingestion_jobs_repo_dedupe_key", "ingestion_jobs", ["repository_id", "dedupe_key"],
        unique=True, postgresql_where=sa.text("dedupe_key IS NOT NULL"),
    )


def downgrade() -> None:
    op.drop_index("uq_ingestion_jobs_repo_dedupe_key", table_name="ingestion_jobs")
    op.drop_column("ingestion_jobs", "dedupe_key")
