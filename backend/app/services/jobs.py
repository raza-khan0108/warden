"""Create ingestion jobs and hand them to Celery (never run inline in a request)."""
from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import func, select, text, update
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import IngestionJob, Repository
from app.models.ingestion_job import JOB_KINDS

log = logging.getLogger(__name__)

ACTIVE = ("queued", "running")
REAP_ERROR = (
    "Job timed out: no progress for over {minutes} minutes (the worker was probably stopped "
    "or ran out of memory). Re-index to retry."
)


def _lock_key(repository_id: uuid.UUID) -> int:
    # Must match app.workers.tasks._lock_key (not imported: tasks imports heavy modules).
    n = (repository_id.int >> 64) ^ (repository_id.int & ((1 << 64) - 1))
    return n - (1 << 64) if n >= (1 << 63) else n


def _locked_repo_ids(db: Session, repo_ids: set[uuid.UUID]) -> set[uuid.UUID]:
    """Repos whose per-repo advisory lock is currently held by a live worker session."""
    if not repo_ids:
        return set()
    rows = db.execute(
        text(
            "SELECT classid::bigint, objid::bigint FROM pg_locks "
            "WHERE locktype = 'advisory' AND objsubid = 1 AND granted "
            "AND database = (SELECT oid FROM pg_database WHERE datname = current_database())"
        )
    ).all()
    held = {(int(c) << 32) | int(o) for c, o in rows}
    return {r for r in repo_ids if (_lock_key(r) & ((1 << 64) - 1)) in held}


def reap_stuck_jobs(
    db: Session, *, now: datetime | None = None, timeout_seconds: int | None = None,
    org_id: uuid.UUID | None = None,
) -> list[uuid.UUID]:
    """Fail queued/running jobs idle past the timeout and unstick their repositories.

    Last activity has no heartbeat column: GREATEST(created_at, started_at) (a retried job is
    re-queued with its old started_at, so backoff waits are not mistaken for age). Running jobs
    whose repo advisory lock is still held by a live worker are left alone. Known limit: a
    queued job legitimately waiting behind a long-running job on the same repo is reaped too
    once it passes the timeout; it is safe to re-index. `org_id=None` sweeps every org, one
    org-scoped pass at a time. Idempotent; row locks (SKIP LOCKED) make concurrent calls safe.
    """
    if org_id is None:
        orgs = list(db.scalars(
            select(IngestionJob.org_id).where(IngestionJob.status.in_(ACTIVE)).distinct()
        ))
        out: list[uuid.UUID] = []
        for oid in orgs:
            out.extend(reap_stuck_jobs(db, now=now, timeout_seconds=timeout_seconds, org_id=oid))
        return out

    timeout = get_settings().job_stuck_seconds if timeout_seconds is None else timeout_seconds
    now = now or datetime.now(UTC)
    cutoff = now - timedelta(seconds=timeout)
    activity = func.greatest(IngestionJob.created_at, func.coalesce(IngestionJob.started_at,
                                                                    IngestionJob.created_at))
    rows = db.execute(
        select(IngestionJob.id, IngestionJob.repository_id, IngestionJob.status)
        .where(IngestionJob.org_id == org_id, IngestionJob.status.in_(ACTIVE),
               activity < cutoff)
        .with_for_update(skip_locked=True)
    ).all()
    if not rows:
        db.rollback()
        return []
    live = _locked_repo_ids(db, {r.repository_id for r in rows if r.status == "running"})
    ids = [r.id for r in rows if not (r.status == "running" and r.repository_id in live)]
    if not ids:
        db.rollback()
        return []
    reaped = list(db.execute(
        update(IngestionJob)
        .where(IngestionJob.org_id == org_id, IngestionJob.id.in_(ids),
               IngestionJob.status.in_(ACTIVE))
        .values(status="failed", finished_at=now, error=REAP_ERROR.format(minutes=timeout // 60))
        .returning(IngestionJob.id, IngestionJob.repository_id)
    ).all())
    for repo_id in {r.repository_id for r in reaped}:
        still_active = db.scalar(
            select(IngestionJob.id).where(
                IngestionJob.org_id == org_id, IngestionJob.repository_id == repo_id,
                IngestionJob.status.in_(ACTIVE),
            ).limit(1)
        )
        if still_active is not None:
            continue
        db.execute(
            update(Repository)
            .where(Repository.org_id == org_id, Repository.id == repo_id,
                   Repository.index_status == "indexing")
            .values(index_status=text(
                "CASE WHEN last_indexed_sha IS NULL THEN 'pending' ELSE 'failed' END"
            ))
        )
    db.commit()
    log.warning("reaped %d stuck ingestion job(s) for org %s", len(reaped), org_id)
    return [r.id for r in reaped]


def enqueue_job(
    db: Session, org_id: uuid.UUID, repository_id: uuid.UUID, kind: str,
    payload: dict[str, Any] | None = None,
) -> IngestionJob:
    if kind not in JOB_KINDS:
        raise ValueError(f"unknown job kind {kind!r}")
    reap_stuck_jobs(db, org_id=org_id)
    repo_id = db.scalar(
        select(Repository.id).where(Repository.id == repository_id, Repository.org_id == org_id)
    )
    if repo_id is None:
        raise LookupError("repository not found in this organization")
    job = IngestionJob(
        org_id=org_id, repository_id=repository_id, kind=kind, status="queued",
        payload=dict(payload or {}),
    )
    db.add(job)
    db.commit()
    from app.workers.tasks import run_ingestion_job  # local import avoids cycles at import time

    run_ingestion_job.delay(str(job.id), str(org_id))  # after commit
    return job
