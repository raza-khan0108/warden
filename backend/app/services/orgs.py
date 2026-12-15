"""Org and membership business logic. Every query filters on org_id."""
import uuid

from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models import Membership, Organization, Role, User


class OrgError(Exception):
    def __init__(self, status_code: int, detail: str) -> None:
        self.status_code = status_code
        self.detail = detail


def create_org(db: Session, user: User, name: str, slug: str) -> Organization:
    if db.scalar(select(Organization.id).where(Organization.slug == slug)):
        raise OrgError(409, "Slug already in use")
    org = Organization(name=name, slug=slug)
    db.add(org)
    try:
        db.flush()
        db.add(Membership(user_id=user.id, org_id=org.id, role=Role.owner))
        db.commit()
    except IntegrityError:
        db.rollback()
        raise OrgError(409, "Slug already in use") from None
    return org


def list_orgs_with_role(db: Session, user_id: uuid.UUID) -> list[tuple[Organization, Role]]:
    """Orgs reached only through the caller's own memberships."""
    rows = db.execute(
        select(Organization, Membership.role)
        .join(Membership, Membership.org_id == Organization.id)
        .where(Membership.user_id == user_id)
        .order_by(Organization.name)
    )
    return [(o, r) for o, r in rows]


def get_org(db: Session, org_id: uuid.UUID) -> Organization | None:
    return db.scalar(select(Organization).where(Organization.id == org_id))


def list_members(db: Session, org_id: uuid.UUID) -> list[tuple[Membership, User]]:
    rows = db.execute(
        select(Membership, User)
        .join(User, User.id == Membership.user_id)
        .where(Membership.org_id == org_id)
        .order_by(User.login)
    )
    return [(m, u) for m, u in rows]


def _get_member_locked(db: Session, org_id: uuid.UUID, user_id: uuid.UUID) -> Membership:
    m = db.scalar(
        select(Membership)
        .where(Membership.org_id == org_id, Membership.user_id == user_id)
        .with_for_update()
    )
    if m is None:
        raise OrgError(404, "Member not found")
    return m


def _owner_count(db: Session, org_id: uuid.UUID) -> int:
    return db.scalar(
        select(func.count()).select_from(Membership).where(
            Membership.org_id == org_id, Membership.role == Role.owner
        )
    ) or 0


def _lock_owners(db: Session, org_id: uuid.UUID) -> None:
    # Serialize concurrent owner changes within this org.
    db.execute(
        select(Membership.id)
        .where(Membership.org_id == org_id, Membership.role == Role.owner)
        .with_for_update()
    ).all()


def update_member_role(
    db: Session, org_id: uuid.UUID, user_id: uuid.UUID, role: Role
) -> tuple[Membership, User]:
    _lock_owners(db, org_id)
    m = _get_member_locked(db, org_id, user_id)
    if m.role == Role.owner and role != Role.owner and _owner_count(db, org_id) <= 1:
        db.rollback()
        raise OrgError(409, "Cannot demote the last owner")
    m.role = role
    db.commit()
    user = db.get(User, user_id)
    assert user is not None
    return m, user


def remove_member(db: Session, org_id: uuid.UUID, user_id: uuid.UUID) -> None:
    _lock_owners(db, org_id)
    m = _get_member_locked(db, org_id, user_id)
    if m.role == Role.owner and _owner_count(db, org_id) <= 1:
        db.rollback()
        raise OrgError(409, "Cannot remove the last owner")
    db.execute(
        delete(Membership).where(Membership.org_id == org_id, Membership.user_id == user_id)
    )
    db.commit()


