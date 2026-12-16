"""eval tables: eval_sets, eval_cases, eval_runs, eval_results

Composite (org_id, ...) foreign keys force a child row into the same org as its parent.
The runtime role gets access through the default privileges set up in 0012.

Revision ID: 0018
Revises: 0017
"""
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "0018"
down_revision = "0017"
branch_labels = None
depends_on = None


def _org_col() -> sa.Column:
    return sa.Column(
        "org_id", sa.Uuid(), sa.ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=False,
    )


def _created_at() -> sa.Column:
    return sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"),
                     nullable=False)


def upgrade() -> None:
    op.create_table(
        "eval_sets",
        sa.Column("id", sa.Uuid(), primary_key=True),
        _org_col(),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column(
            "repository_id", sa.Uuid(), sa.ForeignKey("repositories.id", ondelete="SET NULL"),
            nullable=True,
        ),
        _created_at(),
        sa.UniqueConstraint("org_id", "name", name="uq_eval_sets_org_name"),
        sa.UniqueConstraint("org_id", "id", name="uq_eval_sets_org_id_id"),
        sa.CheckConstraint("kind IN ('retrieval', 'chat', 'pr_review')", name="ck_eval_sets_kind"),
    )
    op.create_index("ix_eval_sets_org_id", "eval_sets", ["org_id"])

    op.create_table(
        "eval_cases",
        sa.Column("id", sa.Uuid(), primary_key=True),
        _org_col(),
        sa.Column("eval_set_id", sa.Uuid(), nullable=False),
        sa.Column("slug", sa.String(), nullable=False),
        sa.Column("question", sa.String(), nullable=False),
        sa.Column("expected_chunks", postgresql.JSONB(), server_default=sa.text("'[]'::jsonb"),
                  nullable=False),
        sa.Column("expected_answer", sa.String(), nullable=True),
        sa.Column("split", sa.String(), server_default=sa.text("'tune'"), nullable=False),
        sa.Column("spec", postgresql.JSONB(), server_default=sa.text("'{}'::jsonb"),
                  nullable=False),
        _created_at(),
        sa.ForeignKeyConstraint(
            ["org_id", "eval_set_id"], ["eval_sets.org_id", "eval_sets.id"],
            name="fk_eval_cases_set_org", ondelete="CASCADE",
        ),
        sa.UniqueConstraint("eval_set_id", "slug", name="uq_eval_cases_set_slug"),
        sa.UniqueConstraint("org_id", "id", name="uq_eval_cases_org_id_id"),
        sa.CheckConstraint("split IN ('tune', 'heldout')", name="ck_eval_cases_split"),
    )
    op.create_index("ix_eval_cases_org_id", "eval_cases", ["org_id"])

    op.create_table(
        "eval_runs",
        sa.Column("id", sa.Uuid(), primary_key=True),
        _org_col(),
        sa.Column("eval_set_id", sa.Uuid(), nullable=False),
        sa.Column("agent_version", sa.String(), nullable=False),
        sa.Column("status", sa.String(), server_default=sa.text("'running'"), nullable=False),
        sa.Column("config", postgresql.JSONB(), server_default=sa.text("'{}'::jsonb"),
                  nullable=False),
        sa.Column("summary", postgresql.JSONB(), server_default=sa.text("'{}'::jsonb"),
                  nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), server_default=sa.text("now()"),
                  nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["org_id", "eval_set_id"], ["eval_sets.org_id", "eval_sets.id"],
            name="fk_eval_runs_set_org", ondelete="CASCADE",
        ),
        sa.UniqueConstraint("org_id", "id", name="uq_eval_runs_org_id_id"),
        sa.CheckConstraint("status IN ('running', 'completed', 'failed')",
                           name="ck_eval_runs_status"),
    )
    op.create_index(
        "ix_eval_runs_org_set_started", "eval_runs",
        ["org_id", "eval_set_id", sa.text("started_at DESC")],
    )

    op.create_table(
        "eval_results",
        sa.Column("id", sa.Uuid(), primary_key=True),
        _org_col(),
        sa.Column("eval_run_id", sa.Uuid(), nullable=False),
        sa.Column("eval_case_id", sa.Uuid(), nullable=False),
        sa.Column("retrieval_hit", sa.Boolean(), nullable=True),
        sa.Column("rank", sa.Integer(), nullable=True),
        sa.Column("faithfulness_score", sa.Float(), nullable=True),
        sa.Column("answer_excerpt", sa.String(), nullable=True),
        sa.Column("judge", postgresql.JSONB(), server_default=sa.text("'{}'::jsonb"),
                  nullable=False),
        sa.Column("error", sa.String(), nullable=True),
        _created_at(),
        sa.ForeignKeyConstraint(
            ["org_id", "eval_run_id"], ["eval_runs.org_id", "eval_runs.id"],
            name="fk_eval_results_run_org", ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["org_id", "eval_case_id"], ["eval_cases.org_id", "eval_cases.id"],
            name="fk_eval_results_case_org", ondelete="CASCADE",
        ),
        sa.UniqueConstraint("eval_run_id", "eval_case_id", name="uq_eval_results_run_case"),
        sa.CheckConstraint("rank IS NULL OR rank >= 1", name="ck_eval_results_rank"),
        sa.CheckConstraint(
            "faithfulness_score IS NULL OR (faithfulness_score >= 0 AND faithfulness_score <= 1)",
            name="ck_eval_results_faithfulness",
        ),
    )
    op.create_index("ix_eval_results_org_run", "eval_results", ["org_id", "eval_run_id"])


def downgrade() -> None:
    op.drop_index("ix_eval_results_org_run", table_name="eval_results")
    op.drop_table("eval_results")
    op.drop_index("ix_eval_runs_org_set_started", table_name="eval_runs")
    op.drop_table("eval_runs")
    op.drop_index("ix_eval_cases_org_id", table_name="eval_cases")
    op.drop_table("eval_cases")
    op.drop_index("ix_eval_sets_org_id", table_name="eval_sets")
    op.drop_table("eval_sets")
