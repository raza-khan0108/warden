import uuid
from datetime import date, datetime

from sqlalchemy import BigInteger, Date, DateTime, ForeignKey, Index, UniqueConstraint, func, text
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, IdMixin


class OrgTokenUsage(IdMixin, Base):
    """Tokens spent per org per UTC day (atomic upsert via services/llm_store)."""

    __tablename__ = "org_token_usage"
    __table_args__ = (
        UniqueConstraint("org_id", "day", name="uq_org_token_usage_org_day"),
        Index("ix_org_token_usage_org_id", "org_id"),
    )

    org_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"))
    day: Mapped[date] = mapped_column(Date)
    input_tokens: Mapped[int] = mapped_column(BigInteger, default=0, server_default=text("0"))
    output_tokens: Mapped[int] = mapped_column(BigInteger, default=0, server_default=text("0"))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
