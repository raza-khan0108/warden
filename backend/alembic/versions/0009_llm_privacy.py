"""llm privacy + router state: repositories.is_private/github_private, llm_cache, org_token_usage

Revision ID: 0009
Revises: 0008
"""
import sqlalchemy as sa

from alembic import op

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None

NOW = sa.text("now()")


def _org_fk() -> sa.Column:
    return sa.Column(
        "org_id", sa.Uuid(), sa.ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
    )


def upgrade() -> None:
    # Fail closed: every existing repo becomes private (also github_private) until synced.
    op.add_column(
        "repositories",
        sa.Column("is_private", sa.Boolean(), server_default=sa.true(), nullable=False),
    )
    op.add_column(
        "repositories",
        sa.Column("github_private", sa.Boolean(), server_default=sa.true(), nullable=False),
    )

    op.create_table(
        "llm_cache",
        sa.Column("id", sa.Uuid(), primary_key=True),
        _org_fk(),
        sa.Column("cache_key", sa.String(), nullable=False),
        sa.Column("provider", sa.String(), nullable=False),
        sa.Column("model", sa.String(), nullable=False),
        sa.Column("response", sa.Text(), nullable=False),
        sa.Column("input_tokens", sa.Integer(), server_default="0", nullable=False),
        sa.Column("output_tokens", sa.Integer(), server_default="0", nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=NOW, nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("org_id", "cache_key", name="uq_llm_cache_org_key"),
    )
    op.create_index("ix_llm_cache_org_id", "llm_cache", ["org_id"])

    op.create_table(
        "org_token_usage",
        sa.Column("id", sa.Uuid(), primary_key=True),
        _org_fk(),
        sa.Column("day", sa.Date(), nullable=False),
        sa.Column("input_tokens", sa.BigInteger(), server_default="0", nullable=False),
        sa.Column("output_tokens", sa.BigInteger(), server_default="0", nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=NOW, nullable=False),
        sa.UniqueConstraint("org_id", "day", name="uq_org_token_usage_org_day"),
    )
    op.create_index("ix_org_token_usage_org_id", "org_token_usage", ["org_id"])


def downgrade() -> None:
    op.drop_table("org_token_usage")
    op.drop_table("llm_cache")
    op.drop_column("repositories", "github_private")
    op.drop_column("repositories", "is_private")
