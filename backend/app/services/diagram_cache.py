"""Cached import graph: request -> cache row, Celery job builds it. Every query filters org_id.

Cache key (org_id, repository_id, commit_sha). Status building | ready | failed. A request for
a repo whose current sha has no row inserts a `building` row (ON CONFLICT DO NOTHING, so only
one racer enqueues) and queues the job; meanwhile the newest ready graph of an older sha is
served marked `stale`.
"""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import and_, delete, or_, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import DiagramCache, Repository
from app.services.diagram_graph import load_raw_graph, make_payload, slice_payload
from app.services.symbol_graph import ensure_graph

log = logging.getLogger(__name__)


def clamp_limit(limit: int | None) -> int:
    s = get_settings()
    hard = max(1, s.diagram_hard_max_nodes)
    default = min(max(1, s.diagram_max_nodes), hard)
    if limit is None:
        return default
    return max(1, min(limit, hard))


def _row(db: Session, org_id: uuid.UUID, repo_id: uuid.UUID, sha: str) -> DiagramCache | None:
    return db.scalar(
        select(DiagramCache).where(
            DiagramCache.org_id == org_id,
            DiagramCache.repository_id == repo_id,
            DiagramCache.commit_sha == sha,
        )
    )


def _latest_ready_other(
    db: Session, org_id: uuid.UUID, repo_id: uuid.UUID, sha: str
) -> DiagramCache | None:
    return db.scalar(
        select(DiagramCache)
        .where(
            DiagramCache.org_id == org_id,
            DiagramCache.repository_id == repo_id,
            DiagramCache.commit_sha != sha,
            DiagramCache.status == "ready",
            DiagramCache.graph.is_not(None),
        )
        .order_by(DiagramCache.updated_at.desc())
        .limit(1)
    )


def _start_build(db: Session, org_id: uuid.UUID, repo_id: uuid.UUID, sha: str) -> None:
    """Insert (or reset a failed/stuck) row to `building` and queue the job once."""
    ins = (
        pg_insert(DiagramCache)
        .values(id=uuid.uuid4(), org_id=org_id, repository_id=repo_id, commit_sha=sha,
                status="building")
        .on_conflict_do_nothing(constraint="uq_diagram_cache_key")
        .returning(DiagramCache.id)
    )
    won = db.execute(ins).scalar() is not None
    db.commit()
    if not won:
        return
    _queue(db, org_id, repo_id, sha)


def _reset_and_build(db: Session, org_id: uuid.UUID, row: DiagramCache) -> None:
    # Compare-and-set: only the caller that still sees the stuck/failed state wins, so
    # concurrent pollers queue one rebuild and a row that just became ready is never clobbered.
    cutoff = datetime.now(UTC) - timedelta(seconds=get_settings().diagram_build_stuck_seconds)
    won = db.execute(
        update(DiagramCache)
        .where(
            DiagramCache.id == row.id, DiagramCache.org_id == org_id,
            or_(
                DiagramCache.status == "failed",
                and_(DiagramCache.status == "building", DiagramCache.updated_at < cutoff),
            ),
        )
        .values(status="building", error=None, updated_at=datetime.now(UTC))
        .returning(DiagramCache.id)
    ).scalar() is not None
    db.commit()
    if not won:
        return
    _queue(db, org_id, row.repository_id, row.commit_sha)


def _queue(db: Session, org_id: uuid.UUID, repo_id: uuid.UUID, sha: str) -> None:
    from app.workers.tasks import build_diagram_graph  # local import avoids cycles

    try:
        build_diagram_graph.delay(str(org_id), str(repo_id), sha)
    except Exception:  # noqa: BLE001  broker down must not leave a forever-building row
        log.exception("failed to enqueue diagram build for repo %s", repo_id)
        db.execute(
            update(DiagramCache)
            .where(
                DiagramCache.org_id == org_id,
                DiagramCache.repository_id == repo_id,
                DiagramCache.commit_sha == sha,
            )
            .values(status="failed", error="Could not queue the graph build; try again.")
        )
        db.commit()


def get_status(
    db: Session, org_id: uuid.UUID, repo: Repository, limit: int | None = None,
    retry: bool = False,
) -> dict:
    """GraphStatusOut dict for the repo's current indexed sha (starts a build when missing)."""
    sha = repo.last_indexed_sha
    if not sha or repo.org_id != org_id:
        raise ValueError("repository has not been indexed yet")
    s = get_settings()
    lim = clamp_limit(limit)
    hard = max(1, s.diagram_hard_max_nodes)
    row = _row(db, org_id, repo.id, sha)
    if row is None:
        _start_build(db, org_id, repo.id, sha)
        row = _row(db, org_id, repo.id, sha)
    elif row.status == "building":
        age = datetime.now(UTC) - (row.updated_at or datetime.now(UTC))
        if age > timedelta(seconds=s.diagram_build_stuck_seconds):
            _reset_and_build(db, org_id, row)
            db.refresh(row)
    elif row.status == "failed" and retry:
        _reset_and_build(db, org_id, row)
        db.refresh(row)

    base = {"sha": sha, "default_limit": clamp_limit(None), "max_limit": hard,
            "stale": False, "graph_sha": None, "graph": None, "error": None}
    if row is not None and row.status == "ready" and row.graph:
        return {**base, "status": "ready", "graph_sha": sha,
                "graph": slice_payload(row.graph, lim, hard)}
    status = row.status if row is not None else "building"
    old = _latest_ready_other(db, org_id, repo.id, sha)
    out = {**base, "status": status, "error": row.error if row is not None else None}
    if old is not None:
        out.update(stale=True, graph_sha=old.commit_sha,
                   graph=slice_payload(old.graph, lim, hard))
    return out


def build_and_store(db: Session, org_id: uuid.UUID, repo_id: uuid.UUID, sha: str) -> str:
    """Worker body. Returns ready | failed | superseded | missing."""
    repo = db.scalar(
        select(Repository).where(Repository.id == repo_id, Repository.org_id == org_id)
    )
    row = _row(db, org_id, repo_id, sha)
    if repo is None or row is None:
        return "missing"
    try:
        built_sha = ensure_graph(db, org_id, repo)
        if built_sha != sha:  # repo re-indexed meanwhile: next request builds the new sha
            db.execute(delete(DiagramCache).where(
                DiagramCache.id == row.id, DiagramCache.org_id == org_id))
            db.commit()
            return "superseded"
        payload = make_payload(
            load_raw_graph(db, org_id, repo_id, sha), sha,
            max(1, get_settings().diagram_hard_max_nodes),
        )
        db.execute(
            update(DiagramCache)
            .where(DiagramCache.id == row.id, DiagramCache.org_id == org_id)
            .values(status="ready", graph=payload, error=None, updated_at=datetime.now(UTC))
        )
        db.commit()
    except Exception as exc:  # noqa: BLE001
        db.rollback()
        log.warning("diagram build failed for repo %s: %s", repo_id, type(exc).__name__)
        db.execute(
            update(DiagramCache)
            .where(DiagramCache.id == row.id, DiagramCache.org_id == org_id)
            .values(status="failed", error=f"Graph build failed ({type(exc).__name__}).")
        )
        db.commit()
        return "failed"
    _prune(db, org_id, repo_id, sha)
    return "ready"


def _prune(db: Session, org_id: uuid.UUID, repo_id: uuid.UUID, keep_sha: str) -> None:
    """Keep the current sha plus the single newest other ready row (the stale fallback)."""
    keep = {keep_sha}
    other = _latest_ready_other(db, org_id, repo_id, keep_sha)
    if other is not None:
        keep.add(other.commit_sha)
    db.execute(
        delete(DiagramCache).where(
            DiagramCache.org_id == org_id,
            DiagramCache.repository_id == repo_id,
            DiagramCache.commit_sha.not_in(keep),
        )
    )
    db.commit()
