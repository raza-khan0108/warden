import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, IdMixin, TimestampMixin


def _org_fk() -> Mapped[uuid.UUID]:
    return mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"))


class EvalSet(IdMixin, TimestampMixin, Base):
    """A named collection of eval cases. kind: retrieval | chat | pr_review."""

    __tablename__ = "eval_sets"
    __table_args__ = (
        UniqueConstraint("org_id", "name", name="uq_eval_sets_org_name"),
        UniqueConstraint("org_id", "id", name="uq_eval_sets_org_id_id"),
        CheckConstraint("kind IN ('retrieval', 'chat', 'pr_review')", name="ck_eval_sets_kind"),
        Index("ix_eval_sets_org_id", "org_id"),
    )

    org_id: Mapped[uuid.UUID] = _org_fk()
    name: Mapped[str]
    kind: Mapped[str]
    repository_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("repositories.id", ondelete="SET NULL"), nullable=True
    )


class EvalCase(IdMixin, TimestampMixin, Base):
    """One question/scenario. slug is the stable id from cases.jsonl; split: tune | heldout."""

    __tablename__ = "eval_cases"
    __table_args__ = (
        ForeignKeyConstraint(
            ["org_id", "eval_set_id"], ["eval_sets.org_id", "eval_sets.id"],
            name="fk_eval_cases_set_org", ondelete="CASCADE",
        ),
        UniqueConstraint("eval_set_id", "slug", name="uq_eval_cases_set_slug"),
        UniqueConstraint("org_id", "id", name="uq_eval_cases_org_id_id"),
        CheckConstraint("split IN ('tune', 'heldout')", name="ck_eval_cases_split"),
        Index("ix_eval_cases_org_id", "org_id"),
    )

    org_id: Mapped[uuid.UUID] = _org_fk()
    eval_set_id: Mapped[uuid.UUID]
    slug: Mapped[str]
    question: Mapped[str]
    # list of {path, symbol, line_range}
    expected_chunks: Mapped[Any] = mapped_column(
        JSONB, default=list, server_default=text("'[]'::jsonb")
    )
    expected_answer: Mapped[str | None] = mapped_column(nullable=True)
    split: Mapped[str] = mapped_column(default="tune", server_default=text("'tune'"))
    # kind-specific data, e.g. planted bugs for pr_review
    spec: Mapped[Any] = mapped_column(JSONB, default=dict, server_default=text("'{}'::jsonb"))


class EvalRun(IdMixin, Base):
    """One execution of an eval set. status: running | completed | failed."""

    __tablename__ = "eval_runs"
    __table_args__ = (
        ForeignKeyConstraint(
            ["org_id", "eval_set_id"], ["eval_sets.org_id", "eval_sets.id"],
            name="fk_eval_runs_set_org", ondelete="CASCADE",
        ),
        UniqueConstraint("org_id", "id", name="uq_eval_runs_org_id_id"),
        CheckConstraint("status IN ('running', 'completed', 'failed')",
                        name="ck_eval_runs_status"),
        Index("ix_eval_runs_org_set_started", "org_id", "eval_set_id", text("started_at DESC")),
    )

    org_id: Mapped[uuid.UUID] = _org_fk()
    eval_set_id: Mapped[uuid.UUID]
    # code sha + prompt versions + embedder
    agent_version: Mapped[str]
    status: Mapped[str] = mapped_column(default="running", server_default=text("'running'"))
    config: Mapped[Any] = mapped_column(JSONB, default=dict, server_default=text("'{}'::jsonb"))
    summary: Mapped[Any] = mapped_column(JSONB, default=dict, server_default=text("'{}'::jsonb"))
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("now()")
    )
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class EvalResult(IdMixin, TimestampMixin, Base):
    """Outcome of one case in one run."""

    __tablename__ = "eval_results"
    __table_args__ = (
        ForeignKeyConstraint(
            ["org_id", "eval_run_id"], ["eval_runs.org_id", "eval_runs.id"],
            name="fk_eval_results_run_org", ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["org_id", "eval_case_id"], ["eval_cases.org_id", "eval_cases.id"],
            name="fk_eval_results_case_org", ondelete="CASCADE",
        ),
        UniqueConstraint("eval_run_id", "eval_case_id", name="uq_eval_results_run_case"),
        CheckConstraint("rank IS NULL OR rank >= 1", name="ck_eval_results_rank"),
        CheckConstraint(
            "faithfulness_score IS NULL OR (faithfulness_score >= 0 AND faithfulness_score <= 1)",
            name="ck_eval_results_faithfulness",
        ),
        Index("ix_eval_results_org_run", "org_id", "eval_run_id"),
    )

    org_id: Mapped[uuid.UUID] = _org_fk()
    eval_run_id: Mapped[uuid.UUID]
    eval_case_id: Mapped[uuid.UUID]
    retrieval_hit: Mapped[bool | None] = mapped_column(nullable=True)
    rank: Mapped[int | None] = mapped_column(nullable=True)
    faithfulness_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    answer_excerpt: Mapped[str | None] = mapped_column(nullable=True)
    judge: Mapped[Any] = mapped_column(JSONB, default=dict, server_default=text("'{}'::jsonb"))
    error: Mapped[str | None] = mapped_column(nullable=True)
