"""args hashes on tool_calls/approvals; repositories.access_status; integrations.suspended_at

Revision ID: 0011
Revises: 0010
"""
import sqlalchemy as sa

from alembic import op

revision = "0011"
down_revision = "0010"
branch_labels = None
depends_on = None

ACCESS_STATUSES = ("active", "suspended", "revoked", "removed")


def upgrade() -> None:
    op.add_column("tool_calls", sa.Column("args_sha256", sa.Text(), nullable=True))
    op.add_column("approvals", sa.Column("args_sha256", sa.Text(), nullable=True))
    op.add_column(
        "repositories",
        sa.Column("access_status", sa.String(), server_default=sa.text("'active'"), nullable=False),
    )
    op.create_check_constraint(
        "ck_repositories_access_status", "repositories",
        "access_status IN (" + ", ".join(repr(a) for a in ACCESS_STATUSES) + ")",
    )
    op.create_index(
        "ix_repositories_org_access_status", "repositories", ["org_id", "access_status"]
    )
    op.add_column(
        "integrations", sa.Column("suspended_at", sa.DateTime(timezone=True), nullable=True)
    )


def downgrade() -> None:
    op.drop_column("integrations", "suspended_at")
    op.drop_index("ix_repositories_org_access_status", table_name="repositories")
    op.drop_constraint("ck_repositories_access_status", "repositories", type_="check")
    op.drop_column("repositories", "access_status")
    op.drop_column("approvals", "args_sha256")
    op.drop_column("tool_calls", "args_sha256")
