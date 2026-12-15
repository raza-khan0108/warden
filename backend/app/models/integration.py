import uuid
from datetime import datetime

from sqlalchemy import BigInteger, DateTime, ForeignKey, LargeBinary, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, IdMixin, TimestampMixin


class Integration(IdMixin, TimestampMixin, Base):
    __tablename__ = "integrations"
    __table_args__ = (UniqueConstraint("org_id", "type", name="uq_integrations_org_type"),)

    org_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"))
    type: Mapped[str]
    installation_id: Mapped[int] = mapped_column(BigInteger, unique=True)
    encrypted_creds: Mapped[bytes | None] = mapped_column(LargeBinary)
    # Set while GitHub has the installation suspended (see services/installations.py).
    suspended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
