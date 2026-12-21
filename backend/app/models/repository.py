import uuid
from datetime import datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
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
# Whether Warden may still act on the repo: `active` = covered by a live installation.
# removed = dropped from the installation, revoked = installation deleted, suspended = GitHub
# suspended the installation. Documents are kept; only `active` repos may be indexed or written to.
ACCESS_STATUSES = ("active", "suspended", "revoked", "removed")
# installation = connected through the org's GitHub App installation (may be written to after
# approval). public_url = added by pasting a public repo link: read-only, no installation, no
# webhooks, never a target of write tools.
REPO_SOURCES = ("installation", "public_url")


class Repository(IdMixin, TimestampMixin, Base):
    __tablename__ = "repositories"
    __table_args__ = (
        UniqueConstraint("org_id", "github_repo_id", name="uq_repositories_org_github_repo"),
        Index("ix_repositories_org_id", "org_id"),
        Index("ix_repositories_org_access_status", "org_id", "access_status"),
        CheckConstraint(
            "access_status IN (" + ", ".join(repr(a) for a in ACCESS_STATUSES) + ")",
            name="ck_repositories_access_status",
        ),
        CheckConstraint(
            "source IN (" + ", ".join(repr(a) for a in REPO_SOURCES) + ")",
            name="ck_repositories_source",
        ),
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
    access_status: Mapped[str] = mapped_column(
        default="active", server_default=text("'active'")
    )
    source: Mapped[str] = mapped_column(
        default="installation", server_default=text("'installation'")
    )
    # Opt-in: webhook-triggered PR reviews spend model quota, so they are off by default.
    auto_review_prs: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=text("false")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
