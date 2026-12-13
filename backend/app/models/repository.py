import uuid
from datetime import datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, IdMixin, TimestampMixin

INDEX_STATUSES = ("pending", "indexing", "ready", "failed")


class Repository(IdMixin, TimestampMixin, Base):
    __tablename__ = "repositories"
    __table_args__ = (
        UniqueConstraint("org_id", "github_repo_id", name="uq_repositories_org_github_repo"),
        Index("ix_repositories_org_id", "org_id"),
    )

    org_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"))
    github_repo_id: Mapped[int] = mapped_column(BigInteger)
    full_name: Mapped[str]
    default_branch: Mapped[str]
    last_indexed_sha: Mapped[str | None]
    index_status: Mapped[str] = mapped_column(default="pending", server_default=text("'pending'"))
    # Fail closed: private unless GitHub says public. github_private is GitHub's own flag;
    # an owner may force is_private=True but never False while github_private is True.
    is_private: Mapped[bool] = mapped_column(
        Boolean, default=True, server_default=text("true")
    )
    github_private: Mapped[bool] = mapped_column(
        Boolean, default=True, server_default=text("true")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
