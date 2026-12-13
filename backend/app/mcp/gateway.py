"""The single choke point between agents and GitHub.

`execute()` is what agents call. It validates, applies policy, checks the repo allowlist, records
a `tool_calls` row and an audit entry, runs READ tools, and for WRITE tools stops at
`pending_approval` WITHOUT calling any handler. `execute_approved()` is the only code path that
runs a write, and only after an `approvals` row with decision=approve exists, is unexpired, and
an atomic UPDATE ... WHERE status='approved' claims the call. Writes are never auto-retried.

org_id comes from the caller's authenticated context; the repository and installation are
derived from the database. Nothing the model emits is trusted for org, installation or policy.
"""
from __future__ import annotations

import hashlib
import json
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

import jsonschema
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import get_settings
from app.mcp import github_tools, registry
from app.mcp.redact import redact, redact_exception, redact_text
from app.mcp.token_mint import mint_installation_token
from app.models import Approval, Repository, ToolCall
from app.services import audit, policy, tenancy

ERROR_CAP = 1000


@dataclass
class RunContext:
    run_id: uuid.UUID | None = None
    user_id: uuid.UUID | None = None
    actor: str = "agent"
    idempotency_key: str | None = None


@dataclass
class ToolResult:
    status: str
    tool_call_id: uuid.UUID | None = None
    result: Any = None
    error: str | None = None


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _canonical_hash(args: Any) -> str:
    try:
        blob = json.dumps(args, sort_keys=True, separators=(",", ":"), default=str)
    except (TypeError, ValueError):
        blob = repr(args)
    return hashlib.sha256(blob.encode()).hexdigest()


def _actor(ctx: RunContext) -> str:
    base = ctx.actor or "agent"
    return f"{base}:{ctx.run_id}" if ctx.run_id else base


def _to_result(row: ToolCall) -> ToolResult:
    return ToolResult(row.status, row.id, row.result, row.error)


def _safe_args(args: Any) -> dict:
    red = redact(args)
    return red if isinstance(red, dict) else {"_non_object": red}


def _finish_denied(
    db: Session, org_id: uuid.UUID, row: ToolCall | None, tool_name: str, actor: str, reason: str
) -> ToolResult:
    reason = redact_text(reason)[:ERROR_CAP]
    audit.record(
        db, org_id, actor, "tool.denied", tool_name,
        {"reason": reason, "tool_call_id": str(row.id) if row else None},
    )
    db.commit()
    return ToolResult("denied", row.id if row else None, None, reason)


def _insert_call(db: Session, row: ToolCall) -> ToolCall | None:
    """Insert, or return None when (org_id, idempotency_key) already exists."""
    try:
        with db.begin_nested():
            db.add(row)
            db.flush()
        return row
    except IntegrityError:
        return None


def _existing(db: Session, org_id: uuid.UUID, key: str) -> ToolCall | None:
    return db.scalar(
        select(ToolCall).where(ToolCall.org_id == org_id, ToolCall.idempotency_key == key)
    )


def execute(
    db: Session,
    org_id: uuid.UUID,
    tool: str,
    args: Any,
    run_context: RunContext | None = None,
) -> ToolResult:
    ctx = run_context or RunContext()
    actor = _actor(ctx)
    tool_name = redact_text(str(tool))[:100]
    args_hash = _canonical_hash(args)
    key = ctx.idempotency_key or f"{ctx.run_id or uuid.uuid4()}:{tool_name}:{args_hash[:32]}"
    key = key[:200]
    safe_args = _safe_args(args)

    t = registry.get(tool)
    row = ToolCall(
        org_id=org_id, agent_run_id=ctx.run_id, requested_by=ctx.user_id, tool=tool_name,
        args=safe_args, risk=t.risk if t else "unknown", status="denied", idempotency_key=key,
    )

    # Idempotent replay: return the stored state, run nothing, create nothing.
    prior = _existing(db, org_id, key)
    if prior is not None:
        if prior.tool != tool_name or prior.args != safe_args:
            return ToolResult("denied", None, None, "idempotency key reused for a different call")
        return _to_result(prior)

    audit.record(db, org_id, actor, "tool.requested", tool_name, {"args_hash": args_hash})

    # 1. unknown tool
    if t is None:
        row.error = "unknown tool"
        if _insert_call(db, row) is None:
            return _to_result(_existing(db, org_id, key))
        return _finish_denied(db, org_id, row, tool_name, actor, "unknown tool")

    # 2. schema validation, before anything runs
    try:
        if not isinstance(args, dict):
            raise jsonschema.ValidationError("arguments must be an object")
        jsonschema.validate(args, t.schema)
    except jsonschema.ValidationError as e:
        reason = f"invalid arguments: {e.message}"[:ERROR_CAP]
        row.error = redact_text(reason)
        if _insert_call(db, row) is None:
            return _to_result(_existing(db, org_id, key))
        return _finish_denied(db, org_id, row, tool_name, actor, reason)

    # 3. policy
    pol = policy.resolve(db, org_id, t)
    if not pol.enabled:
        row.error = "tool disabled by policy"
        if _insert_call(db, row) is None:
            return _to_result(_existing(db, org_id, key))
        return _finish_denied(db, org_id, row, tool_name, actor, "tool disabled by policy")

    # 4. repo allowlist: org-scoped lookup by full_name; installation from the org's integration
    repo = db.scalar(
        select(Repository).where(
            Repository.org_id == org_id, Repository.full_name == args["repo"]
        )
    )
    integ = tenancy.get_integration(db, org_id, "github")
    if repo is None or integ is None:
        row.error = "repository is not connected to this organization"
        if _insert_call(db, row) is None:
            return _to_result(_existing(db, org_id, key))
        return _finish_denied(db, org_id, row, tool_name, actor, row.error)

    row.repository_id = repo.id
    row.risk = pol.risk

    # 5. write (or approval-forced read): record and STOP. No handler is called here.
    if pol.requires_approval:
        row.status = "pending_approval"
        row.expires_at = _now() + timedelta(seconds=get_settings().approval_ttl_seconds)
        row.error = None
        if _insert_call(db, row) is None:
            return _to_result(_existing(db, org_id, key))
        audit.record(
            db, org_id, actor, "tool.pending_approval", tool_name,
            {"tool_call_id": str(row.id), "repo": repo.full_name, "risk": pol.risk,
             "expires_at": row.expires_at.isoformat()},
        )
        db.commit()
        return _to_result(row)

    # 6. read: run now
    row.status = "completed"
    if _insert_call(db, row) is None:
        return _to_result(_existing(db, org_id, key))
    try:
        result = _run_read(db, org_id, t, repo, integ.installation_id, args)
        row.result = redact(result)
        audit.record(
            db, org_id, actor, "tool.read", tool_name,
            {"tool_call_id": str(row.id), "repo": repo.full_name},
        )
    except Exception as e:  # noqa: BLE001 - any handler failure is recorded, never raised
        row.status = "failed"
        row.error = redact_exception(e, ERROR_CAP)
        audit.record(
            db, org_id, actor, "tool.failed", tool_name,
            {"tool_call_id": str(row.id), "error": row.error},
        )
    row.executed_at = _now()
    db.commit()
    return _to_result(row)


def _run_read(db, org_id, t, repo, installation_id: int, args: dict) -> dict:
    handler = github_tools.READ_HANDLERS.get(t.handler)
    if handler is None or t.risk != "read":
        raise RuntimeError("no read handler for tool")
    ctx = github_tools.HandlerContext(
        db=db, org_id=org_id, repo_id=repo.id, repo_full_name=repo.full_name,
        installation_id=installation_id,
    )
    return handler(ctx, args)


def execute_approved(
    db: Session, org_id: uuid.UUID, tool_call_id: uuid.UUID, actor: str = "system:gateway"
) -> ToolResult:
    """Run a pending call that a human approved. The only path that executes a write."""
    row = db.scalar(
        select(ToolCall)
        .where(ToolCall.id == tool_call_id, ToolCall.org_id == org_id)
        .execution_options(populate_existing=True)
    )
    if row is None:
        return ToolResult("denied", None, None, "tool call not found")

    approval = db.scalar(
        select(Approval).where(
            Approval.org_id == org_id,
            Approval.tool_call_id == tool_call_id,
            Approval.decision == "approve",
        )
    )
    if approval is None:
        return _to_result(row)  # no approval on record: never run
    if row.expires_at is not None and row.expires_at < _now():
        return _to_result(row)  # approval of an expired call is not honoured here

    # Atomic claim. rowcount 0 means someone else already claimed/finished it: do nothing.
    claimed = db.execute(
        update(ToolCall)
        .where(
            ToolCall.id == tool_call_id,
            ToolCall.org_id == org_id,
            ToolCall.status == "approved",
        )
        .values(status="executing")
        .returning(ToolCall.id)
    ).first()
    if claimed is None:
        db.rollback()
        fresh = db.scalar(
            select(ToolCall)
            .where(ToolCall.id == tool_call_id, ToolCall.org_id == org_id)
            .execution_options(populate_existing=True)
        )
        return _to_result(fresh) if fresh else ToolResult("denied", None, None, "not found")
    audit.record(db, org_id, actor, "tool.executing", row.tool, {"tool_call_id": str(row.id)})
    db.commit()  # 'executing' is durable BEFORE any network call
    db.refresh(row)

    token: str | None = None
    try:
        t = registry.get(row.tool)
        if t is None:
            raise RuntimeError("tool no longer registered")
        jsonschema.validate(row.args, t.schema)
        if not policy.resolve(db, org_id, t).enabled:
            raise RuntimeError("tool disabled by policy")
        repo = db.scalar(
            select(Repository).where(
                Repository.org_id == org_id, Repository.id == row.repository_id
            )
        )
        integ = tenancy.get_integration(db, org_id, "github")
        if repo is None or integ is None or repo.full_name != row.args.get("repo"):
            raise RuntimeError("repository no longer connected to this organization")
        if t.risk == "read":
            result = _run_read(db, org_id, t, repo, integ.installation_id, row.args)
        else:
            token = mint_installation_token(
                integ.installation_id, repo.full_name, t.permissions
            )
            result = github_tools.run_write(t.handler, repo.full_name, row.args, token)
        row.status = "executed"
        row.result = redact(result)
        row.error = None
        action, meta = "tool.executed", {"tool_call_id": str(row.id)}
    except Exception as e:  # noqa: BLE001 - recorded as failed; never retried automatically
        db.rollback()
        row = db.get(ToolCall, tool_call_id, populate_existing=True)
        row.status = "failed"
        row.error = redact_exception(e, ERROR_CAP)
        action, meta = "tool.failed", {"tool_call_id": str(row.id), "error": row.error}
    finally:
        token = None  # noqa: F841 - drop the only reference
    row.executed_at = _now()
    audit.record(db, org_id, actor, action, row.tool, meta)
    db.commit()
    return _to_result(row)
