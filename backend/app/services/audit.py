"""Append-only audit trail. Insert only: no update/delete helper exists, and Postgres triggers
reject UPDATE/DELETE/TRUNCATE on audit_logs. Metadata is always redacted. Flushes but does not
commit; the caller's transaction decides."""
from __future__ import annotations

import threading
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy.orm import Session

from app.mcp.redact import redact, redact_text
from app.models import AuditLog

_ts_lock = threading.Lock()
_last_ts = datetime.min.replace(tzinfo=timezone.utc)


def _next_ts() -> datetime:
    """Strictly increasing per process, so coarse clocks never reorder or tie entries."""
    global _last_ts
    with _ts_lock:
        now = datetime.now(timezone.utc)
        _last_ts = now if now > _last_ts else _last_ts + timedelta(microseconds=1)
        return _last_ts


def record(
    db: Session,
    org_id: uuid.UUID,
    actor: str,
    action: str,
    target: str | None = None,
    metadata: dict[str, Any] | None = None,
) -> AuditLog:
    row = AuditLog(
        org_id=org_id,
        actor=redact_text(actor)[:200],
        action=action,
        target=redact_text(target)[:300] if target else None,
        meta=redact(metadata or {}),
        # now() is the transaction start time (identical for a whole request); use the wall
        # clock so entries order correctly within one transaction.
        ts=_next_ts(),
    )
    db.add(row)
    db.flush()
    return row
