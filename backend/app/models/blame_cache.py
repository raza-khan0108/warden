import uuid
from typing import Any

from sqlalchemy import ForeignKey, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, IdMixin, TimestampMixin


class BlameCache(IdMixin, TimestampMixin, Base):
    """Blame for an immutable (repo, sha, path); never expires."""

    __tablename__ = "blame_cache"
    __table_args__ = (
        UniqueConstraint(
            "org_id", "repository_id", "commit_sha", "path", name="uq_blame_cache_key"
        ),
    )

    org_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"))
    repository_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("repositories.id", ondelete="CASCADE")
    )
    commit_sha: Mapped[str]
    path: Mapped[str]
    data: Mapped[Any] = mapped_column(JSONB)
