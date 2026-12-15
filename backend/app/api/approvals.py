"""Approval inbox API. Owner only. Approving is a human HTTP action, never an agent tool."""
import logging
import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from app.api.deps import OrgContext, require_owner
from app.db import get_db
from app.mcp.redact import redact_exception
from app.models import ToolCall
from app.schemas import ApprovalContextOut, RejectRequest, ToolCallOut
from app.services import approvals as svc

log = logging.getLogger(__name__)
router = APIRouter(tags=["approvals"])


def _resume_agent(db: Session, org_id: uuid.UUID, row: ToolCall) -> None:
    """After the decision is committed: continue the linked agent run. Never fails the request."""
    if row.agent_run_id is None:
        return
    try:
        from app.agents import gateway_agent

        gateway_agent.resume_run(db, org_id, row.agent_run_id)
    except Exception as e:  # noqa: BLE001 - an agent error must never undo an approval
        db.rollback()
        log.warning("agent resume failed run=%s: %s", row.agent_run_id, redact_exception(e, 200))


def _sync_review(db: Session, org_id: uuid.UUID, row: ToolCall) -> None:
    """Make a linked PR review follow the decision. Never fails the request."""
    try:
        from app.services import pr_reviews

        pr_reviews.mark_decided(db, org_id, row.id)
    except Exception as e:  # noqa: BLE001
        db.rollback()
        log.warning("pr review sync failed call=%s: %s", row.id, redact_exception(e, 200))


def _out(db: Session, org_id: uuid.UUID, row: ToolCall) -> ToolCallOut:
    out = ToolCallOut.model_validate(row)
    a = svc.decision_for(db, org_id, row.id)
    if a is not None:
        out.decision, out.decided_by, out.decision_reason = a.decision, a.decided_by, a.reason
    return out


def _guard(fn, *args):
    try:
        return fn(*args)
    except svc.ApprovalError as e:
        raise HTTPException(e.status_code, e.detail) from None


@router.get("/orgs/{org_id}/approvals", response_model=list[ToolCallOut],
            summary="List write tool calls awaiting or past a decision")
def list_approvals(
    status: Annotated[str | None, Query(max_length=32)] = None,
    ctx: OrgContext = Depends(require_owner),
    db: Session = Depends(get_db),
):
    """Owner only. `status=pending` is an alias for pending_approval."""
    return [_out(db, ctx.org_id, r) for r in svc.list_calls(db, ctx.org_id, status)]


@router.post("/orgs/{org_id}/approvals/{tool_call_id}/approve", response_model=ToolCallOut,
             summary="Approve and execute a pending write")
def approve(tool_call_id: uuid.UUID, ctx: OrgContext = Depends(require_owner),
            db: Session = Depends(get_db)):
    """Owner only. Repeat approvals return the stored result and run nothing. 409 if
    rejected/expired."""
    row = _guard(svc.approve, db, ctx.org_id, tool_call_id, ctx.user)
    _resume_agent(db, ctx.org_id, row)
    _sync_review(db, ctx.org_id, row)
    return _out(db, ctx.org_id, row)


@router.post("/orgs/{org_id}/approvals/{tool_call_id}/reject", response_model=ToolCallOut,
             summary="Reject a pending write")
def reject(tool_call_id: uuid.UUID, body: RejectRequest | None = None,
           ctx: OrgContext = Depends(require_owner), db: Session = Depends(get_db)):
    row = _guard(svc.reject, db, ctx.org_id, tool_call_id, ctx.user,
                 body.reason if body else None)
    _resume_agent(db, ctx.org_id, row)
    _sync_review(db, ctx.org_id, row)
    return _out(db, ctx.org_id, row)


@router.get("/orgs/{org_id}/approvals/{tool_call_id}/context", response_model=ApprovalContextOut,
            summary="Context for deciding on a pending write")
def approval_context(tool_call_id: uuid.UUID, ctx: OrgContext = Depends(require_owner),
                     db: Session = Depends(get_db)):
    """Owner only. Draft comment, linked PR review and the stored PR diff (redacted, capped at
    200000 characters). Nothing is fetched from GitHub; `diff_source` is `unavailable` when no
    diff was indexed. 404 if the call is not in this org."""
    from app.services import pr_reviews

    out = pr_reviews.approval_context(db, ctx.org_id, tool_call_id)
    if out is None:
        raise HTTPException(404, "approval not found")
    return out
