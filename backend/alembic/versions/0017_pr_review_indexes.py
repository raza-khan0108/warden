"""pr_reviews: indexes on tool_call_id and (org_id, status); pr_updated_at ordering column

Revision ID: 0017
Revises: 0016
"""
import sqlalchemy as sa

from alembic import op

revision = "0017"
down_revision = "0016"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("pr_reviews", sa.Column("pr_updated_at", sa.DateTime(timezone=True),
                                          nullable=True))
    op.create_index("ix_pr_reviews_tool_call_id", "pr_reviews", ["tool_call_id"])
    op.create_index("ix_pr_reviews_org_status", "pr_reviews", ["org_id", "status"])


def downgrade() -> None:
    op.drop_index("ix_pr_reviews_org_status", table_name="pr_reviews")
    op.drop_index("ix_pr_reviews_tool_call_id", table_name="pr_reviews")
    op.drop_column("pr_reviews", "pr_updated_at")
