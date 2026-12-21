from sqlalchemy import BigInteger, CheckConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, IdMixin, TimestampMixin


class User(IdMixin, TimestampMixin, Base):
    """Global (not org-scoped) identity; org access is via memberships.

    A user signs in with GitHub (`github_id`) or Google (`google_sub`); at least one is set.
    The two providers are never linked automatically, so one person may have two users.
    """

    __tablename__ = "users"
    __table_args__ = (
        CheckConstraint(
            "github_id IS NOT NULL OR google_sub IS NOT NULL", name="ck_users_identity"
        ),
    )

    github_id: Mapped[int | None] = mapped_column(BigInteger, unique=True)
    google_sub: Mapped[str | None] = mapped_column(unique=True)
    login: Mapped[str]
    email: Mapped[str | None]
    avatar_url: Mapped[str | None]
