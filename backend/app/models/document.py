import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import DateTime, ForeignKey, Index, Text, UniqueConstraint, func, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, IdMixin, TimestampMixin

SOURCE_TYPES = ("code", "doc", "issue", "pr")


class Document(IdMixin, TimestampMixin, Base):
    __tablename__ = "documents"
    __table_args__ = (
        UniqueConstraint(
            "repository_id", "source_type", "path", name="uq_documents_repo_type_path"
        ),
        Index("ix_documents_org_id", "org_id"),
        Index("ix_documents_repository_id", "repository_id"),
    )

    org_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"))
    repository_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("repositories.id", ondelete="CASCADE")
    )
    source_type: Mapped[str]
    path: Mapped[str]
    url: Mapped[str | None]
    commit_sha: Mapped[str | None]
    content_hash: Mapped[str]
    version: Mapped[int] = mapped_column(default=1, server_default=text("1"))
    title: Mapped[str | None]
    body: Mapped[str | None] = mapped_column(Text)
    diff: Mapped[str | None] = mapped_column(Text)
    # Full decoded file text for code/doc documents (used by export); None for issues/PRs
    # and for rows indexed before migration 0004 until their next (re)ingest.
    content: Mapped[str | None] = mapped_column(Text)
    meta: Mapped[dict[str, Any]] = mapped_column(
        "metadata", JSONB, default=dict, server_default=text("'{}'::jsonb")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
