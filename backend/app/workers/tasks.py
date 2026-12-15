"""Celery tasks. `process_job` holds the logic so it is testable without a worker."""
from __future__ import annotations

import logging
import random
import re
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import select, text, update

from app.config import get_settings
from app.db import SessionLocal, engine
from app.models import IngestionJob, Repository
from app.services.embeddings import EmbeddingError
from app.services.github_app import GitHubError
from app.services.ingest import IngestError, ingest_issues_prs, ingest_repo
from app.workers.celery_app import celery_app

log = logging.getLogger(__name__)

MAX_ERROR_CHARS = 1000
BUSY_RETRY_SECONDS = 15
MAX_BUSY_RETRIES = 240
_PERMANENT_HTTP = {400, 401, 404, 410, 422}
_SECRET_RE = re.compile(
    r"(gh[pousr]_[A-Za-z0-9]{8,}|github_pat_[A-Za-z0-9_]{8,}|sk-[A-Za-z0-9_-]{8,}|pa-[A-Za-z0-9_-]{8,}"
    r"|(?i:bearer)\s+[A-Za-z0-9._-]{8,}|eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_.-]+)"
)


def sanitize_error(exc: BaseException) -> str:
    msg = f"{type(exc).__name__}: {exc}"
    return _SECRET_RE.sub("[redacted]", msg)[:MAX_ERROR_CHARS]


def is_permanent(exc: BaseException) -> bool:
    if isinstance(exc, IngestError):
        return True
    if isinstance(exc, GitHubError):
        return exc.status in _PERMANENT_HTTP
    if isinstance(exc, EmbeddingError):
        return not exc.retryable
    return False


def backoff_seconds(attempt: int) -> float:
    """Exponential backoff with jitter: 5s, 10s, 20s ... capped at 10 min."""
    base = min(5 * 2 ** max(attempt - 1, 0), 600)
    return base + random.uniform(0, base * 0.25)


def _lock_key(repository_id: uuid.UUID) -> int:
    n = (repository_id.int >> 64) ^ (repository_id.int & ((1 << 64) - 1))
    return n - (1 << 64) if n >= (1 << 63) else n


@dataclass
class Outcome:
    status: str  # done | busy | retry | failed | missing | skipped
    countdown: float = 0
    error: str | None = None


def process_job(job_id: uuid.UUID, org_id: uuid.UUID) -> Outcome:
    db = SessionLocal()
    lock_conn = None
    key = None
    try:
        job = db.scalar(
            select(IngestionJob).where(IngestionJob.id == job_id, IngestionJob.org_id == org_id)
        )
        if job is None:
            return Outcome("missing")
        if job.status in ("completed", "failed"):
            return Outcome("skipped")
        repository_id = job.repository_id

        # One running job per repository: session-level advisory lock on a dedicated connection.
        key = _lock_key(repository_id)
        lock_conn = engine.connect().execution_options(isolation_level="AUTOCOMMIT")
        if not lock_conn.execute(text("SELECT pg_try_advisory_lock(:k)"), {"k": key}).scalar():
            return Outcome("busy", countdown=BUSY_RETRY_SECONDS + random.uniform(0, 5))

        job.status = "running"
        job.attempts = (job.attempts or 0) + 1
        job.started_at = datetime.now(UTC)
        job.finished_at = None
        job.error = None
        db.commit()
        attempt = job.attempts
        payload = dict(job.payload or {})
        try:
            if job.kind in ("full", "incremental"):
                stats = ingest_repo(
                    db, org_id, repository_id,
                    sha=payload.get("sha"),
                    paths=payload.get("paths") if job.kind == "incremental" else None,
                    removed=payload.get("removed") if job.kind == "incremental" else None,
                    kind=job.kind,
                    mark_failed=False,
                )
            elif job.kind == "issues":
                stats = ingest_issues_prs(
                    db, org_id, repository_id, since=payload.get("since"),
                    numbers=payload.get("numbers"),
                )
            else:
                raise IngestError(f"unknown job kind {job.kind!r}")
        except Exception as exc:  # noqa: BLE001
            db.rollback()
            err = sanitize_error(exc)
            final = is_permanent(exc) or attempt > get_settings().ingest_max_retries
            job = db.scalar(
                select(IngestionJob).where(IngestionJob.id == job_id, IngestionJob.org_id == org_id)
            )
            job.error = err
            if final:
                job.status = "failed"
                job.finished_at = datetime.now(UTC)
                if job.kind in ("full", "incremental"):
                    db.execute(
                        update(Repository)
                        .where(Repository.id == repository_id, Repository.org_id == org_id)
                        .values(index_status="failed")
                    )
            else:
                job.status = "queued"
            db.commit()
            log.warning("ingestion job %s attempt %s failed: %s", job_id, attempt, err)
            return Outcome("failed" if final else "retry", backoff_seconds(attempt), err)

        job.status = "completed"
        job.finished_at = datetime.now(UTC)
        job.payload = {**payload, "stats": stats}
        job.error = None
        db.commit()
        return Outcome("done")
    finally:
        if lock_conn is not None:
            try:
                if key is not None:
                    lock_conn.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": key})
            finally:
                lock_conn.close()
        db.close()


@celery_app.task(bind=True, name="warden.run_ingestion_job", max_retries=MAX_BUSY_RETRIES + 20)
def run_ingestion_job(self, job_id: str, org_id: str) -> dict:
    out = process_job(uuid.UUID(job_id), uuid.UUID(org_id))
    if out.status in ("busy", "retry"):
        if out.status == "busy" and self.request.retries >= MAX_BUSY_RETRIES:
            return {"status": "busy-gave-up"}
        raise self.retry(countdown=out.countdown, exc=None)
    return {"status": out.status}


@celery_app.task(name="warden.build_diagram_graph")
def build_diagram_graph(org_id: str, repository_id: str, sha: str) -> dict:
    """Build and cache the import graph for (org, repo, sha); see services/diagram_cache.py."""
    from app.services.diagram_cache import build_and_store

    db = SessionLocal()
    try:
        return {"status": build_and_store(
            db, uuid.UUID(org_id), uuid.UUID(repository_id), sha)}
    finally:
        db.close()


class TransientReviewError(Exception):
    """Broker/db trouble while running a review; the task retries these only."""


def process_review(org_id: uuid.UUID, review_id: uuid.UUID) -> str:
    """Run one PR review; any pipeline error ends the review `failed` (redacted), not a retry.

    run_review claims only queued/failed rows, so a duplicate delivery of this task is a no-op.
    Only OperationalError/InterfaceError (db connectivity) is raised as transient."""
    from sqlalchemy.exc import InterfaceError, OperationalError

    from app.agents import pr_review
    from app.mcp.redact import redact_exception
    from app.models import PrReview

    db = SessionLocal()
    try:
        try:
            return pr_review.run_review(db, org_id, review_id).status
        except LookupError:
            return "missing"
        except (OperationalError, InterfaceError) as exc:
            db.rollback()
            raise TransientReviewError(sanitize_error(exc)) from None
        except Exception as exc:  # noqa: BLE001 - never leave a review `running`
            db.rollback()
            log.warning("pr review %s crashed: %s", review_id, type(exc).__name__)
            db.execute(
                update(PrReview)
                .where(PrReview.id == review_id, PrReview.org_id == org_id,
                       PrReview.status.in_(("queued", "running")))
                .values(status="failed", skip_reason=redact_exception(exc, 300))
            )
            db.commit()
            return "failed"
    finally:
        db.close()


@celery_app.task(bind=True, name="warden.run_pr_review", max_retries=3)
def run_pr_review(self, org_id: str, review_id: str) -> dict:
    try:
        status = process_review(uuid.UUID(org_id), uuid.UUID(review_id))
    except TransientReviewError as exc:
        if self.request.retries >= self.max_retries:
            return {"status": "gave-up"}
        raise self.retry(countdown=backoff_seconds(self.request.retries + 1), exc=exc) from None
    return {"status": status}


@celery_app.task(name="warden.sweep_stuck")
def sweep_stuck() -> dict:
    """Periodic (celery beat): fail stuck jobs and reviews, expire stale approvals.

    Each step is independent; one failing never blocks the others. Idempotent."""
    from app.services import approvals, pr_reviews
    from app.services.jobs import reap_stuck_jobs

    db = SessionLocal()
    out: dict = {}
    try:
        for name, fn in (("jobs", reap_stuck_jobs),
                         ("reviews", pr_reviews.reap_stuck_reviews)):
            try:
                out[name] = len(fn(db))
            except Exception as exc:  # noqa: BLE001
                db.rollback()
                log.warning("sweep %s failed: %s", name, type(exc).__name__)
                out[name] = "error"
        try:
            expired = approvals.expire_stale(db)
            for org_id, call_id in expired:
                try:
                    pr_reviews.mark_decided(db, org_id, call_id)
                except Exception as exc:  # noqa: BLE001
                    db.rollback()
                    log.warning("sweep review sync failed: %s", type(exc).__name__)
            out["approvals"] = len(expired)
        except Exception as exc:  # noqa: BLE001
            db.rollback()
            log.warning("sweep approvals failed: %s", type(exc).__name__)
            out["approvals"] = "error"
        return out
    finally:
        db.close()
