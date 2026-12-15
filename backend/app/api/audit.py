"""Read-only audit log API (owner only). There is deliberately no write endpoint."""
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import OrgContext, require_owner
from app.db import get_db
from app.models import AuditLog
from app.schemas import AuditLogOut

router = APIRouter(tags=["audit"])


@router.get("/orgs/{org_id}/audit", response_model=list[AuditLogOut],
            summary="Query the append-only audit log")
def list_audit(
    action: Annotated[str | None, Query(max_length=100)] = None,
    actor: Annotated[str | None, Query(max_length=200)] = None,
    target: Annotated[str | None, Query(max_length=300)] = None,
    since: datetime | None = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    ctx: OrgContext = Depends(require_owner),
    db: Session = Depends(get_db),
):
    q = select(AuditLog).where(AuditLog.org_id == ctx.org_id)
    if action:
        q = q.where(AuditLog.action == action)
    if actor:
        q = q.where(AuditLog.actor == actor)
    if target:
        q = q.where(AuditLog.target == target)
    if since:
        q = q.where(AuditLog.ts >= since)
    rows = db.scalars(q.order_by(AuditLog.ts.desc(), AuditLog.id).limit(limit)).all()
    return [
        AuditLogOut(id=r.id, org_id=r.org_id, actor=r.actor, action=r.action, target=r.target,
                    metadata=r.meta, ts=r.ts)
        for r in rows
    ]
