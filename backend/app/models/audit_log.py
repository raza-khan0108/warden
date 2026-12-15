import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import DateTime, Index, func, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, IdMixin


class AuditLog(IdMixin, Base):
    """Append-only (enforced by Postgres triggers). `org_id` has no FK on purpose."""

    __tablename__ = "audit_logs"
    __table_args__ = (
        Index("ix_audit_logs_org_ts", "org_id", text("ts DESC")),
        Index("ix_audit_logs_org_action", "org_id", "action"),
    )

    org_id: Mapped[uuid.UUID]
    actor: Mapped[str]
    action: Mapped[str]
    target: Mapped[str | None]
    meta: Mapped[dict[str, Any]] = mapped_column(
        "metadata", JSONB, default=dict, server_default=text("'{}'::jsonb")
    )
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
