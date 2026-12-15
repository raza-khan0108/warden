import uuid
from typing import Any

from sqlalchemy import ForeignKey, Index, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, IdMixin, TimestampMixin

SYMBOL_KINDS = ("module", "import", "definition")


class SymbolGraph(IdMixin, TimestampMixin, Base):
    __tablename__ = "symbol_graph"
    __table_args__ = (
        Index("ix_symbol_graph_org_repo_sha", "org_id", "repository_id", "commit_sha"),
    )

    org_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"))
    repository_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("repositories.id", ondelete="CASCADE")
    )
    commit_sha: Mapped[str]
    path: Mapped[str]
    kind: Mapped[str]
    name: Mapped[str]
    target: Mapped[str | None]
    start_line: Mapped[int | None]
    end_line: Mapped[int | None]
    meta: Mapped[dict[str, Any]] = mapped_column(
        "metadata", JSONB, default=dict, server_default=text("'{}'::jsonb")
    )
