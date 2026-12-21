"""Google sign-in, personal workspaces, repositories added by public URL

- users.github_id nullable; users.google_sub (unique, nullable); CHECK one identity present
- organizations.is_personal (default false)
- repositories.source in ('installation', 'public_url') (default 'installation')

Existing rows stay valid (github users, non-personal orgs, installation repos).

Revision ID: 0019
Revises: 0018
"""
import sqlalchemy as sa

from alembic import op

revision = "0019"
down_revision = "0018"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.alter_column("users", "github_id", existing_type=sa.BigInteger(), nullable=True)
    op.add_column("users", sa.Column("google_sub", sa.String(), nullable=True))
    op.create_unique_constraint("uq_users_google_sub", "users", ["google_sub"])
    op.create_check_constraint(
        "ck_users_identity", "users", "github_id IS NOT NULL OR google_sub IS NOT NULL"
    )
    op.add_column(
        "organizations",
        sa.Column("is_personal", sa.Boolean(), server_default=sa.text("false"), nullable=False),
    )
    op.add_column(
        "repositories",
        sa.Column("source", sa.String(), server_default=sa.text("'installation'"), nullable=False),
    )
    op.create_check_constraint(
        "ck_repositories_source", "repositories", "source IN ('installation', 'public_url')"
    )


def downgrade() -> None:
    op.drop_constraint("ck_repositories_source", "repositories", type_="check")
    op.drop_column("repositories", "source")
    op.drop_column("organizations", "is_personal")
    # Google-only users cannot exist in the old schema (github_id NOT NULL): remove them.
    # Their memberships cascade; personal-workspace orgs they leave behind are kept.
    op.execute("DELETE FROM users WHERE github_id IS NULL")
    op.drop_constraint("ck_users_identity", "users", type_="check")
    op.drop_constraint("uq_users_google_sub", "users", type_="unique")
    op.drop_column("users", "google_sub")
    op.alter_column("users", "github_id", existing_type=sa.BigInteger(), nullable=False)
