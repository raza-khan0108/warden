import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, UniqueConstraint, func, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, IdMixin, TimestampMixin

PR_REVIEW_STATUSES = (
    "queued", "running", "awaiting_approval", "posted", "rejected", "superseded", "skipped",
    "failed",
)


class PrReview(IdMixin, TimestampMixin, Base):
    """One review of a pull request at a given head SHA.

    status: queued | running | awaiting_approval | posted | rejected | superseded | skipped |
    failed. trigger: webhook | manual. The comment itself is a `tool_calls` row (tool_call_id).
    """

    __tablename__ = "pr_reviews"
    __table_args__ = (
        UniqueConstraint("repository_id", "pr_number", "head_sha", name="uq_pr_reviews_key"),
        Index("ix_pr_reviews_tool_call_id", "tool_call_id"),
        Index("ix_pr_reviews_org_status", "org_id", "status"),
        CheckConstraint(
            "status IN (" + ", ".join(f"'{s}'" for s in PR_REVIEW_STATUSES) + ")",
            name="ck_pr_reviews_status",
        ),
    )

    org_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("organizations.id", ondelete="CASCADE"), index=True
    )
    repository_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("repositories.id", ondelete="CASCADE")
    )
    pr_number: Mapped[int]
    head_sha: Mapped[str]
    status: Mapped[str] = mapped_column(default="queued", server_default=text("'queued'"))
    trigger: Mapped[str]
    agent_run_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("agent_runs.id", ondelete="SET NULL"), nullable=True
    )
    tool_call_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("tool_calls.id", ondelete="SET NULL"), nullable=True
    )
    findings: Mapped[Any] = mapped_column(
        JSONB, default=list, server_default=text("'[]'::jsonb")
    )
    skip_reason: Mapped[str | None] = mapped_column(nullable=True)
    # GitHub's updated_at of the PR as of the event/read that created this row; orders reviews of
    # different head SHAs of one PR (a late event for an older SHA must not retire a newer one).
    pr_updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
