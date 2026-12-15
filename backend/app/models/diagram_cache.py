import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import DateTime, ForeignKey, UniqueConstraint, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, IdMixin, TimestampMixin


class DiagramCache(IdMixin, TimestampMixin, Base):
    """Import graph for an immutable (org, repo, sha), built by a Celery job.

    status: building | ready | failed. `graph` holds up to DIAGRAM_HARD_MAX_NODES ranked nodes
    so any `limit` up to the hard max is served without a rebuild.
    """

    __tablename__ = "diagram_cache"
    __table_args__ = (
        UniqueConstraint("org_id", "repository_id", "commit_sha", name="uq_diagram_cache_key"),
    )

    org_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"))
    repository_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("repositories.id", ondelete="CASCADE")
    )
    commit_sha: Mapped[str]
    status: Mapped[str] = mapped_column(default="building")
    graph: Mapped[Any | None] = mapped_column(JSONB, nullable=True)
    error: Mapped[str | None] = mapped_column(nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
