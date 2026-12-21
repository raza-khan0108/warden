from sqlalchemy import Boolean, text
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, IdMixin, TimestampMixin


class Organization(IdMixin, TimestampMixin, Base):
    __tablename__ = "organizations"

    name: Mapped[str]
    slug: Mapped[str] = mapped_column(unique=True)
    # A user's auto-created single-owner workspace; the UI never calls it an organization.
    is_personal: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=text("false")
    )
