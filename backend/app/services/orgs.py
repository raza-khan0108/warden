"""Org and membership business logic. Every query filters on org_id."""
import re
import secrets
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


def _slug_base(user: User) -> str:
    raw = user.login or (user.email or "").split("@")[0] or "user"
    base = re.sub(r"[^a-z0-9]+", "-", raw.lower()).strip("-")[:30].strip("-")
    return base or "user"


def get_personal_workspace(db: Session, user_id: uuid.UUID) -> Organization | None:
    """The user's personal workspace, reached only through their own owner membership."""
    return db.scalar(
        select(Organization)
        .join(Membership, Membership.org_id == Organization.id)
        .where(
            Membership.user_id == user_id,
            Membership.role == Role.owner,
            Organization.is_personal.is_(True),
        )
        .order_by(Organization.created_at)
        .limit(1)
    )


def ensure_personal_workspace(db: Session, user: User) -> Organization:
    """Idempotent: return the user's personal workspace, creating org + owner membership in one
    transaction on first use. Concurrent first logins are serialized by locking the user row."""
    db.execute(select(User.id).where(User.id == user.id).with_for_update()).all()
    existing = get_personal_workspace(db, user.id)
    if existing is not None:
        db.commit()
        return existing
    base = _slug_base(user)
    slug = base
    for _ in range(8):
        try:
            with db.begin_nested():
                org = Organization(
                    name=f"{user.login or base}'s workspace", slug=slug, is_personal=True
                )
                db.add(org)
                db.flush()
                db.add(Membership(user_id=user.id, org_id=org.id, role=Role.owner))
            db.commit()
            return org
        except IntegrityError:
            slug = f"{base}-{secrets.token_hex(3)}"
    db.rollback()
    raise OrgError(500, "Could not allocate a workspace")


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


