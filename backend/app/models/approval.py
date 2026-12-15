import uuid
from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, Text, func
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, IdMixin

APPROVAL_DECISIONS = ("approve", "reject")


class Approval(IdMixin, Base):
    """Human decision on a pending write tool call (at most one per call)."""

    __tablename__ = "approvals"
    __table_args__ = (
        CheckConstraint("decision IN ('approve', 'reject')", name="ck_approvals_decision"),
        Index("ix_approvals_org_id", "org_id"),
    )

    org_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"))
    tool_call_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("tool_calls.id", ondelete="CASCADE"), unique=True
    )
    decided_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    decision: Mapped[str]
    reason: Mapped[str | None] = mapped_column(Text)
    args_sha256: Mapped[str | None] = mapped_column(Text)
    decided_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
