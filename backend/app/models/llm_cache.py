import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Index, Text, UniqueConstraint, text
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, IdMixin, TimestampMixin


class LLMCache(IdMixin, TimestampMixin, Base):
    """Cached completion, scoped to an org (never shared across orgs)."""

    __tablename__ = "llm_cache"
    __table_args__ = (
        UniqueConstraint("org_id", "cache_key", name="uq_llm_cache_org_key"),
        Index("ix_llm_cache_org_id", "org_id"),
    )

    org_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"))
    cache_key: Mapped[str]
    provider: Mapped[str]
    model: Mapped[str]
    response: Mapped[str] = mapped_column(Text)
    input_tokens: Mapped[int] = mapped_column(default=0, server_default=text("0"))
    output_tokens: Mapped[int] = mapped_column(default=0, server_default=text("0"))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
