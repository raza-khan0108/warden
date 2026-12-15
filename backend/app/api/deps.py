import uuid
from dataclasses import dataclass

from fastapi import Depends, HTTPException, Request, status
from sqlalchemy.orm import Session

from app.db import get_db
from app.models import Membership, Role, User
from app.services import tenancy
from app.services.sessions import read_session


def current_user(request: Request, db: Session = Depends(get_db)) -> User:
    user_id = read_session(request)
    user = tenancy.get_user(db, user_id) if user_id else None
    if user is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Not authenticated")
    return user


@dataclass
class OrgContext:
    org_id: uuid.UUID
    user: User
    membership: Membership


def org_context(
    org_id: uuid.UUID,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> OrgContext:
    """Resolve org from the `org_id` path param; 403 if the user is not a member."""
    membership = tenancy.get_membership(db, user.id, org_id)
    if membership is None:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Not a member of this organization")
    return OrgContext(org_id=org_id, user=user, membership=membership)


def require_owner(ctx: OrgContext = Depends(org_context)) -> OrgContext:
    if ctx.membership.role != Role.owner:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Owner role required")
    return ctx
