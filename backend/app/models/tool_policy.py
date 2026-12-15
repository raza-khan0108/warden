import uuid
from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, func, text
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, IdMixin

TOOL_RISKS = ("read", "write")
ZERO_UUID = "00000000-0000-0000-0000-000000000000"


class ToolPolicy(IdMixin, Base):
    """Per-org (or global default when org_id is NULL) policy. Can only tighten registry risk."""

    __tablename__ = "tool_policies"
    __table_args__ = (
        CheckConstraint("risk IN ('read', 'write')", name="ck_tool_policies_risk"),
        CheckConstraint(
            "risk <> 'write' OR requires_approval", name="ck_tool_policies_write_needs_approval"
        ),
        Index(
            "uq_tool_policies_org_tool",
            text(f"coalesce(org_id, '{ZERO_UUID}'::uuid)"),
            "tool",
            unique=True,
        ),
    )

    org_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("organizations.id", ondelete="CASCADE")
    )
    tool: Mapped[str]
    risk: Mapped[str]
    requires_approval: Mapped[bool]
    enabled: Mapped[bool] = mapped_column(default=True, server_default=text("true"))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
