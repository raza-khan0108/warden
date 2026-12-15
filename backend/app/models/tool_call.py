import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, Text, UniqueConstraint, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, IdMixin, TimestampMixin

TOOL_CALL_STATUSES = (
    "pending_approval",
    "approved",
    "executing",
    "executed",
    "failed",
    "rejected",
    "expired",
    "denied",
    "completed",
)


class ToolCall(IdMixin, TimestampMixin, Base):
    """One gateway-mediated tool invocation (reads are recorded as `completed`)."""

    __tablename__ = "tool_calls"
    __table_args__ = (
        UniqueConstraint("org_id", "idempotency_key", name="uq_tool_calls_org_idem"),
        CheckConstraint(
            "status IN (" + ", ".join(repr(s) for s in TOOL_CALL_STATUSES) + ")",
            name="ck_tool_calls_status",
        ),
        Index("ix_tool_calls_org_status", "org_id", "status"),
    )

    org_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"))
    agent_run_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("agent_runs.id", ondelete="SET NULL")
    )
    repository_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("repositories.id", ondelete="SET NULL")
    )
    requested_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    tool: Mapped[str]
    args: Mapped[dict[str, Any]] = mapped_column(
        JSONB, default=dict, server_default=text("'{}'::jsonb")
    )
    risk: Mapped[str]
    status: Mapped[str]
    result: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    error: Mapped[str | None] = mapped_column(Text)
    idempotency_key: Mapped[str]
    # SHA-256 of the canonical (tool, repo, installation, args); NULL on a write fails closed.
    args_sha256: Mapped[str | None] = mapped_column(Text)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    executed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
