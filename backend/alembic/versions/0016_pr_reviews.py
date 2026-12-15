"""pr_reviews: one review per (repo, PR, head sha); repositories.auto_review_prs opt-in flag

The runtime role gets access through the default privileges set up in 0012.

Revision ID: 0016
Revises: 0015
"""
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "0016"
down_revision = "0015"
branch_labels = None
depends_on = None

STATUSES = (
    "queued", "running", "awaiting_approval", "posted", "rejected", "superseded", "skipped",
    "failed",
)


def upgrade() -> None:
    op.add_column(
        "repositories",
        sa.Column("auto_review_prs", sa.Boolean(), server_default=sa.text("false"),
                  nullable=False),
    )
    op.create_table(
        "pr_reviews",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "org_id", sa.Uuid(), sa.ForeignKey("organizations.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "repository_id", sa.Uuid(), sa.ForeignKey("repositories.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("pr_number", sa.Integer(), nullable=False),
        sa.Column("head_sha", sa.String(), nullable=False),
        sa.Column("status", sa.String(), server_default=sa.text("'queued'"), nullable=False),
        sa.Column("trigger", sa.String(), nullable=False),
        sa.Column(
            "agent_run_id", sa.Uuid(), sa.ForeignKey("agent_runs.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "tool_call_id", sa.Uuid(), sa.ForeignKey("tool_calls.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("findings", postgresql.JSONB(), server_default=sa.text("'[]'::jsonb"),
                  nullable=False),
        sa.Column("skip_reason", sa.String(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"),
                  nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"),
                  nullable=False),
        sa.UniqueConstraint("repository_id", "pr_number", "head_sha", name="uq_pr_reviews_key"),
        sa.CheckConstraint(
            "status IN (" + ", ".join(f"'{s}'" for s in STATUSES) + ")",
            name="ck_pr_reviews_status",
        ),
    )
    op.create_index("ix_pr_reviews_org_id", "pr_reviews", ["org_id"])


def downgrade() -> None:
    op.drop_index("ix_pr_reviews_org_id", table_name="pr_reviews")
    op.drop_table("pr_reviews")
    op.drop_column("repositories", "auto_review_prs")
