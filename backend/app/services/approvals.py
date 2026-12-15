"""Human approval of pending tool calls. An approval is a separate, explicit owner action.

Every query is scoped by org_id; a tool call in another org is indistinguishable from a missing
one (404). The call row is locked FOR UPDATE so concurrent decisions serialize; the gateway's
atomic claim then guarantees a write runs at most once."""
from __future__ import annotations

import uuid
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.mcp import gateway
from app.mcp.redact import redact_text
from app.models import Approval, ToolCall, User
from app.services import audit

PENDING_ALIASES = {"pending": "pending_approval"}
SETTLED = {"approved", "executing", "executed", "failed"}


class ApprovalError(Exception):
    def __init__(self, status_code: int, detail: str):
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _expire(db: Session, org_id: uuid.UUID, row: ToolCall) -> None:
    row.status = "expired"
    row.decided_at = _now()
    audit.record(
        db, org_id, "system:expiry", "approval.expired", row.tool, {"tool_call_id": str(row.id)}
    )


def _is_expired(row: ToolCall) -> bool:
    if row.status != "pending_approval" or row.expires_at is None:
        return False
    return row.expires_at < _now()


def _lock(db: Session, org_id: uuid.UUID, tool_call_id: uuid.UUID) -> ToolCall:
    row = db.scalar(
        select(ToolCall)
        .where(ToolCall.id == tool_call_id, ToolCall.org_id == org_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if row is None:
        raise ApprovalError(404, "Tool call not found")
    return row


def list_calls(db: Session, org_id: uuid.UUID, status: str | None) -> list[ToolCall]:
    # Lazily expire stale pending calls so the list is truthful.
    stale = db.scalars(
        select(ToolCall)
        .where(
            ToolCall.org_id == org_id,
            ToolCall.status == "pending_approval",
            ToolCall.expires_at < _now(),
        )
        .with_for_update()
    ).all()
    for row in stale:
        _expire(db, org_id, row)
    if stale:
        db.commit()
    # Every call that can need an owner decision, including reads a policy row tightened to
    # require approval (those are risk='read' but still pending_approval). Plain reads that ran
    # immediately are not approvals and stay out of this list unless asked for by status.
    q = select(ToolCall).where(
        ToolCall.org_id == org_id,
        (ToolCall.risk == "write") | (ToolCall.status.in_(("pending_approval", "approved"))),
    )
    if status:
        q = q.where(ToolCall.status == PENDING_ALIASES.get(status, status))
    return list(db.scalars(q.order_by(ToolCall.created_at.desc()).limit(200)))


def get_view(db: Session, org_id: uuid.UUID, tool_call_id: uuid.UUID) -> ToolCall:
    row = db.scalar(
        select(ToolCall).where(ToolCall.id == tool_call_id, ToolCall.org_id == org_id)
    )
    if row is None:
        raise ApprovalError(404, "Tool call not found")
    return row


def decision_for(db: Session, org_id: uuid.UUID, tool_call_id: uuid.UUID) -> Approval | None:
    return db.scalar(
        select(Approval).where(Approval.org_id == org_id, Approval.tool_call_id == tool_call_id)
    )


def approve(db: Session, org_id: uuid.UUID, tool_call_id: uuid.UUID, user: User) -> ToolCall:
    row = _lock(db, org_id, tool_call_id)
    if _is_expired(row):
        _expire(db, org_id, row)
        db.commit()
        raise ApprovalError(409, "Approval window expired; request the action again")
    if row.status == "approved":
        # Approved but never claimed (e.g. the process died after the commit below). The atomic
        # claim in execute_approved keeps this at-most-once, so retrying here is safe.
        db.rollback()
        res = gateway.execute_approved(db, org_id, row.id, actor=f"user:{user.id}")
        return get_view(db, org_id, res.tool_call_id or row.id)
    if row.status in SETTLED:
        db.rollback()
        return row  # repeat approve: stored state, nothing runs
    if row.status != "pending_approval":
        db.rollback()
        raise ApprovalError(409, f"Tool call is {row.status}, not pending approval")

    db.add(Approval(org_id=org_id, tool_call_id=row.id, decided_by=user.id, decision="approve",
                     args_sha256=row.args_sha256))
    row.status = "approved"
    row.decided_at = _now()
    audit.record(
        db, org_id, f"user:{user.id}", "approval.approved", row.tool,
        {"tool_call_id": str(row.id)},
    )
    db.commit()  # releases the row lock; the claim below is atomic
    res = gateway.execute_approved(db, org_id, row.id, actor=f"user:{user.id}")
    return get_view(db, org_id, res.tool_call_id or row.id)


def reject(
    db: Session, org_id: uuid.UUID, tool_call_id: uuid.UUID, user: User, reason: str | None
) -> ToolCall:
    row = _lock(db, org_id, tool_call_id)
    if _is_expired(row):
        _expire(db, org_id, row)
        db.commit()
        raise ApprovalError(409, "Approval window expired")
    if row.status == "rejected":
        db.rollback()
        return row
    if row.status != "pending_approval":
        db.rollback()
        raise ApprovalError(409, f"Tool call is {row.status}, not pending approval")
    clean = redact_text(reason)[:1000] if reason else None
    db.add(
        Approval(
            org_id=org_id, tool_call_id=row.id, decided_by=user.id, decision="reject",
            reason=clean,
        )
    )
    row.status = "rejected"
    row.decided_at = _now()
    audit.record(
        db, org_id, f"user:{user.id}", "approval.rejected", row.tool,
        {"tool_call_id": str(row.id), "reason": clean},
    )
    db.commit()
    return row


def supersede(
    db: Session, org_id: uuid.UUID, tool_call_id: uuid.UUID, reason: str
) -> ToolCall:
    """System action (no human decision): retire a still-pending call that a newer one replaces.

    Locks the row like approve/reject, so it serializes with an in-flight approval. Only
    `pending_approval` changes (to `expired`, which approve/reject already answer with 409);
    every other status is returned untouched with no audit row. No approvals row is written
    and nothing here can reach execute_approved or a GitHub write. The audit metadata carries
    ids, tool and reason only, never the args."""
    row = _lock(db, org_id, tool_call_id)
    if row.status != "pending_approval":
        db.rollback()
        return row
    row.status = "expired"
    row.decided_at = _now()
    audit.record(
        db, org_id, "system:supersede", "tool.superseded", row.tool,
        {
            "tool_call_id": str(row.id),
            "repository_id": str(row.repository_id) if row.repository_id else None,
            "reason": redact_text(reason)[:500],
        },
    )
    db.commit()
    return row


def expire_stale(db: Session, now: datetime | None = None) -> list[tuple[uuid.UUID, uuid.UUID]]:
    """Expire every pending call past its deadline, across orgs (one org-scoped pass at a time).

    The lazy path in `list_calls` only runs when an owner opens the inbox; this lets a periodic
    sweep do it, so a review linked to the call can follow. Returns (org_id, tool_call_id) pairs.
    Row locks (SKIP LOCKED) keep it safe next to an in-flight approve/reject."""
    cutoff = now or _now()
    orgs = list(db.scalars(
        select(ToolCall.org_id).where(
            ToolCall.status == "pending_approval", ToolCall.expires_at < cutoff
        ).distinct()
    ))
    out: list[tuple[uuid.UUID, uuid.UUID]] = []
    for org_id in orgs:
        rows = db.scalars(
            select(ToolCall).where(
                ToolCall.org_id == org_id, ToolCall.status == "pending_approval",
                ToolCall.expires_at < cutoff,
            ).with_for_update(skip_locked=True)
        ).all()
        for row in rows:
            _expire(db, org_id, row)
            out.append((org_id, row.id))
        db.commit()
    return out
