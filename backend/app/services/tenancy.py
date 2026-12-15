"""Tenancy queries. Every org-scoped query filters on org_id explicitly."""
import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Integration, Membership, Organization, Role, User


def get_user(db: Session, user_id: uuid.UUID) -> User | None:
    # users are global (no org_id column)
    return db.get(User, user_id)


def get_membership(db: Session, user_id: uuid.UUID, org_id: uuid.UUID) -> Membership | None:
    return db.scalar(
        select(Membership).where(Membership.org_id == org_id, Membership.user_id == user_id)
    )


def is_owner(db: Session, user_id: uuid.UUID, org_id: uuid.UUID) -> bool:
    m = get_membership(db, user_id, org_id)
    return m is not None and m.role == Role.owner


def list_user_orgs(db: Session, user_id: uuid.UUID) -> list[Organization]:
    # Starts from the user's memberships; org rows are reached only via membership.
    return list(
        db.scalars(
            select(Organization)
            .join(Membership, Membership.org_id == Organization.id)
            .where(Membership.user_id == user_id)
        )
    )


def list_org_members(db: Session, org_id: uuid.UUID) -> list[Membership]:
    return list(db.scalars(select(Membership).where(Membership.org_id == org_id)))


def get_integration(db: Session, org_id: uuid.UUID, type_: str) -> Integration | None:
    return db.scalar(
        select(Integration).where(Integration.org_id == org_id, Integration.type == type_)
    )
