"""Organizations and membership management."""
import uuid

from fastapi import APIRouter, Depends, HTTPException, Response, status
from sqlalchemy.orm import Session

from app.api.deps import OrgContext, current_user, org_context, require_owner
from app.db import get_db
from app.models import Membership, User
from app.schemas import MemberOut, MemberRoleUpdate, OrgCreate, OrgOut
from app.services import orgs as svc

router = APIRouter(tags=["orgs"])


def _member_out(m: Membership, u: User) -> MemberOut:
    return MemberOut(
        user_id=u.id, login=u.login, email=u.email, avatar_url=u.avatar_url, role=m.role
    )


def _raise(e: svc.OrgError) -> HTTPException:
    return HTTPException(e.status_code, e.detail)


@router.post("/orgs", response_model=OrgOut, status_code=201, summary="Create an organization")
def create_org(
    body: OrgCreate, user: User = Depends(current_user), db: Session = Depends(get_db)
) -> OrgOut:
    """Creates an org; the caller becomes its owner. 409 if the slug is taken."""
    try:
        org = svc.create_org(db, user, body.name, body.slug)
    except svc.OrgError as e:
        raise _raise(e) from None
    return OrgOut(id=org.id, name=org.name, role="owner")


@router.get("/orgs", response_model=list[OrgOut], summary="List my organizations")
def list_orgs(user: User = Depends(current_user), db: Session = Depends(get_db)) -> list[OrgOut]:
    """Returns a list of `{id, name, role}` for orgs the caller belongs to."""
    return [OrgOut(id=o.id, name=o.name, role=r) for o, r in svc.list_orgs_with_role(db, user.id)]


@router.get("/orgs/{org_id}", response_model=OrgOut, summary="Get an organization")
def get_org(ctx: OrgContext = Depends(org_context), db: Session = Depends(get_db)) -> OrgOut:
    """Members only (403 otherwise)."""
    org = svc.get_org(db, ctx.org_id)
    if org is None:
        raise HTTPException(404, "Organization not found")
    return OrgOut(id=org.id, name=org.name, role=ctx.membership.role)


@router.get(
    "/orgs/{org_id}/members", response_model=list[MemberOut], summary="List org members"
)
def list_members(
    ctx: OrgContext = Depends(org_context), db: Session = Depends(get_db)
) -> list[MemberOut]:
    """Members only."""
    return [_member_out(m, u) for m, u in svc.list_members(db, ctx.org_id)]


@router.patch(
    "/orgs/{org_id}/members/{user_id}",
    response_model=MemberOut,
    summary="Change a member's role",
)
def update_member(
    user_id: uuid.UUID,
    body: MemberRoleUpdate,
    ctx: OrgContext = Depends(require_owner),
    db: Session = Depends(get_db),
) -> MemberOut:
    """Owner only. 409 if this would demote the org's last owner."""
    try:
        m, u = svc.update_member_role(db, ctx.org_id, user_id, body.role)
    except svc.OrgError as e:
        raise _raise(e) from None
    return _member_out(m, u)


@router.delete(
    "/orgs/{org_id}/members/{user_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Remove a member",
)
def remove_member(
    user_id: uuid.UUID,
    ctx: OrgContext = Depends(require_owner),
    db: Session = Depends(get_db),
) -> Response:
    """Owner only. 409 if this would remove the org's last owner."""
    try:
        svc.remove_member(db, ctx.org_id, user_id)
    except svc.OrgError as e:
        raise _raise(e) from None
    return Response(status_code=status.HTTP_204_NO_CONTENT)
