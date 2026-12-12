"""Create ingestion jobs and hand them to Celery (never run inline in a request)."""
from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import IngestionJob, Repository
from app.models.ingestion_job import JOB_KINDS


def enqueue_job(
    db: Session, org_id: uuid.UUID, repository_id: uuid.UUID, kind: str,
    payload: dict[str, Any] | None = None,
) -> IngestionJob:
    if kind not in JOB_KINDS:
        raise ValueError(f"unknown job kind {kind!r}")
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
