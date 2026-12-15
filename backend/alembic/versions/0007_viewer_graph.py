"""viewer + diagram: blame_cache, symbol_graph, agent_runs

Revision ID: 0007
Revises: 0006
"""
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None

NOW = sa.text("now()")
EMPTY_JSON = sa.text("'{}'::jsonb")


def _org_fk() -> sa.Column:
    return sa.Column(
        "org_id", sa.Uuid(), sa.ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
    )


def _repo_fk() -> sa.Column:
    return sa.Column(
        "repository_id", sa.Uuid(), sa.ForeignKey("repositories.id", ondelete="CASCADE"),
        nullable=False,
    )


def _ts(name: str) -> sa.Column:
    return sa.Column(name, sa.DateTime(timezone=True), server_default=NOW, nullable=False)


def upgrade() -> None:
    op.create_table(
        "blame_cache",
        sa.Column("id", sa.Uuid(), primary_key=True),
        _org_fk(),
        _repo_fk(),
        sa.Column("commit_sha", sa.String(), nullable=False),
        sa.Column("path", sa.String(), nullable=False),
        sa.Column("data", postgresql.JSONB(), nullable=False),
        _ts("created_at"),
        sa.UniqueConstraint(
            "org_id", "repository_id", "commit_sha", "path", name="uq_blame_cache_key"
        ),
    )

    op.create_table(
        "symbol_graph",
        sa.Column("id", sa.Uuid(), primary_key=True),
        _org_fk(),
        _repo_fk(),
        sa.Column("commit_sha", sa.String(), nullable=False),
        sa.Column("path", sa.String(), nullable=False),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("target", sa.String(), nullable=True),
        sa.Column("start_line", sa.Integer(), nullable=True),
        sa.Column("end_line", sa.Integer(), nullable=True),
        sa.Column("metadata", postgresql.JSONB(), server_default=EMPTY_JSON, nullable=False),
        _ts("created_at"),
    )
    op.create_index(
        "ix_symbol_graph_org_repo_sha", "symbol_graph", ["org_id", "repository_id", "commit_sha"]
    )

    op.create_table(
        "agent_runs",
        sa.Column("id", sa.Uuid(), primary_key=True),
        _org_fk(),
        sa.Column(
            "repository_id", sa.Uuid(), sa.ForeignKey("repositories.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("agent_name", sa.String(), nullable=False),
        sa.Column("trigger", sa.String(), nullable=True),
        sa.Column("status", sa.String(), server_default=sa.text("'running'"), nullable=False),
        sa.Column("input", postgresql.JSONB(), server_default=EMPTY_JSON, nullable=False),
        sa.Column("output", postgresql.JSONB(), server_default=EMPTY_JSON, nullable=False),
        sa.Column("tokens", sa.Integer(), nullable=True),
        sa.Column("cost", sa.Numeric(12, 6), nullable=True),
        sa.Column("trace_id", sa.String(), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), server_default=NOW, nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_agent_runs_org_id", "agent_runs", ["org_id"])


def downgrade() -> None:
    op.drop_table("agent_runs")
    op.drop_table("symbol_graph")
    op.drop_table("blame_cache")
