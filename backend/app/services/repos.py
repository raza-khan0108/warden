"""Repository connection, listing, ingestion triggers, jobs and chunk browsing.

Every query filters by org_id. Nothing here writes to GitHub.
"""
from __future__ import annotations

import logging
import uuid
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models import Chunk, Document, IngestionJob, Repository
from app.services import tenancy
from app.services.github_app import (
    GitHubClient,
    GitHubError,
    get_github_client,
    get_public_client,
)
from app.services.jobs import enqueue_job, reap_stuck_jobs

log = logging.getLogger(__name__)

ACTIVE_JOB_STATUSES = ("queued", "running")


class RepoError(Exception):
    def __init__(self, status_code: int, detail: str):
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


def get_repo(db: Session, org_id: uuid.UUID, repo_id: uuid.UUID) -> Repository:
    """Org-scoped lookup; a repo of another org is indistinguishable from a missing one."""
    repo = db.scalar(
        select(Repository).where(Repository.id == repo_id, Repository.org_id == org_id)
    )
    if repo is None:
        raise RepoError(404, "Repository not found")
    return repo


def ensure_active(db: Session, org_id: uuid.UUID, repo_id: uuid.UUID) -> None:
    """Refuse work on a repo GitHub no longer grants access to (org-scoped; missing -> no-op)."""
    status = db.scalar(
        select(Repository.access_status).where(
            Repository.id == repo_id, Repository.org_id == org_id
        )
    )
    if status is not None and status != "active":
        raise RepoError(
            409, f"Repository access is {status}; reinstall or re-grant the GitHub App to resume"
        )


def client_for_org(db: Session, org_id: uuid.UUID) -> GitHubClient:
    integ = tenancy.get_integration(db, org_id, "github")
    if integ is None:
        raise RepoError(409, "GitHub is not connected for this organization; install the app first")
    return get_github_client(int(integ.installation_id))


def client_for_repo(db: Session, org_id: uuid.UUID, repo: Repository) -> GitHubClient:
    """The one place that picks a GitHub client for a repository.

    public_url repos use the installation-free public client (never an installation token);
    installation repos use their org's installation. Raises RepoError(409) if the latter has none.
    """
    if repo.org_id != org_id:  # defensive: never mix a repo with another org's integration
        raise RepoError(404, "Repository not found")
    if repo.source == "public_url":
        return get_public_client()
    return client_for_org(db, org_id)


def list_github_repos(db: Session, org_id: uuid.UUID) -> list[dict[str, Any]]:
    client = client_for_org(db, org_id)
    try:
        raw = client.list_installation_repos()
    except GitHubError as exc:
        log.warning("listing installation repos failed for org %s: %s", org_id, exc)
        raise RepoError(502, "Could not list repositories from GitHub") from None
    connected = set(
        db.scalars(select(Repository.github_repo_id).where(Repository.org_id == org_id))
    )
    return [
        {
            "github_repo_id": int(r["id"]),
            "full_name": r["full_name"],
            "default_branch": r.get("default_branch") or "main",
            "private": bool(r.get("private", False)),
            "connected": int(r["id"]) in connected,
        }
        for r in raw
    ]


def enqueue(db: Session, org_id: uuid.UUID, repo_id: uuid.UUID, kind: str,
             payload: dict[str, Any] | None = None) -> IngestionJob:
    """enqueue_job, but a broker failure must not leave a forever-queued job behind."""
    ensure_active(db, org_id, repo_id)
    try:
        return enqueue_job(db, org_id, repo_id, kind, payload)
    except LookupError:
        raise RepoError(404, "Repository not found") from None
    except Exception:  # noqa: BLE001 - broker unavailable after the row was committed
        db.rollback()
        stuck = db.scalar(
            select(IngestionJob)
            .where(
                IngestionJob.org_id == org_id, IngestionJob.repository_id == repo_id,
                IngestionJob.status == "queued", IngestionJob.attempts == 0,
            )
            .order_by(IngestionJob.created_at.desc())
            .limit(1)
        )
        if stuck is not None:
            stuck.status = "failed"
            stuck.error = "could not hand the job to the worker queue"
            db.commit()
        log.exception("failed to enqueue ingestion job for repo %s", repo_id)
        raise RepoError(503, "Job queue unavailable; try again shortly") from None


def has_active_job(db: Session, org_id: uuid.UUID, repo_id: uuid.UUID) -> bool:
    return db.scalar(
        select(IngestionJob.id).where(
            IngestionJob.org_id == org_id, IngestionJob.repository_id == repo_id,
            IngestionJob.status.in_(ACTIVE_JOB_STATUSES),
        ).limit(1)
    ) is not None


def connect_repo(db: Session, org_id: uuid.UUID, github_repo_id: int
                 ) -> tuple[Repository, IngestionJob]:
    """Connect a repo from the installation's list (GitHub's name/branch are authoritative)."""
    match = next(
        (r for r in list_github_repos(db, org_id) if r["github_repo_id"] == github_repo_id), None
    )
    if match is None:
        raise RepoError(422, "Repository is not available to this organization's installation")
    if match["connected"]:
        raise RepoError(409, "Repository is already connected")
    repo = Repository(
        org_id=org_id, github_repo_id=github_repo_id, full_name=match["full_name"],
        default_branch=match["default_branch"],
        # Fail closed: GitHub's flag decides; the DB default (private) covers missing data.
        is_private=bool(match["private"]), github_private=bool(match["private"]),
    )
    db.add(repo)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise RepoError(409, "Repository is already connected") from None
    return repo, enqueue(db, org_id, repo.id, "full")


def trigger_ingest(db: Session, org_id: uuid.UUID, repo_id: uuid.UUID, kind: str
                   ) -> IngestionJob:
    reap_stuck_jobs(db, org_id=org_id)
    repo = get_repo(db, org_id, repo_id)
    if has_active_job(db, org_id, repo.id):
        raise RepoError(409, "An ingestion job is already queued or running for this repository")
    if kind == "full" and repo.source == "installation":
        refresh_privacy(db, org_id, repo)
    return enqueue(db, org_id, repo.id, kind)


def refresh_privacy(db: Session, org_id: uuid.UUID, repo: Repository) -> None:
    """Best-effort sync of GitHub's `private` flag (one list call; failures are ignored).

    GitHub private -> is_private forced True. GitHub public -> is_private is left as is, so an
    owner's force-private survives and a repo that turned private never silently flips public.
    """
    try:
        match = next(
            (r for r in list_github_repos(db, org_id)
             if r["github_repo_id"] == repo.github_repo_id), None,
        )
    except RepoError:
        return
    if match is None:
        return
    repo.github_private = bool(match["private"])
    if repo.github_private:
        repo.is_private = True
    db.commit()


def set_privacy(db: Session, org_id: uuid.UUID, repo_id: uuid.UUID, is_private: bool
                ) -> Repository:
    """Owner override. Private can always be forced on; a GitHub-private repo cannot be public."""
    repo = get_repo(db, org_id, repo_id)
    if not is_private and repo.github_private:
        raise RepoError(
            409,
            "This repository is private on GitHub, so it cannot be marked public in Warden. "
            "Make it public on GitHub and re-index first.",
        )
    repo.is_private = is_private
    db.commit()
    return repo


def set_auto_review(db: Session, org_id: uuid.UUID, repo_id: uuid.UUID, enabled: bool
                    ) -> Repository:
    """Owner toggle for webhook-triggered PR review drafts (org-scoped lookup)."""
    repo = get_repo(db, org_id, repo_id)
    repo.auto_review_prs = enabled
    db.commit()
    return repo


def list_repos(db: Session, org_id: uuid.UUID) -> list[dict[str, Any]]:
    reap_stuck_jobs(db, org_id=org_id)
    repos = list(
        db.scalars(
            select(Repository).where(Repository.org_id == org_id).order_by(Repository.full_name)
        )
    )
    if not repos:
        return []
    ids = [r.id for r in repos]
    doc_counts = dict(
        db.execute(
            select(Document.repository_id, func.count())
            .where(Document.org_id == org_id, Document.repository_id.in_(ids))
            .group_by(Document.repository_id)
        ).all()
    )
    chunk_counts = dict(
        db.execute(
            select(Document.repository_id, func.count(Chunk.id))
            .join(Chunk, Chunk.document_id == Document.id)
            .where(
                Document.org_id == org_id, Chunk.org_id == org_id,
                Document.repository_id.in_(ids),
            )
            .group_by(Document.repository_id)
        ).all()
    )
    last_jobs = {
        j.repository_id: j
        for j in db.scalars(
            select(IngestionJob)
            .where(IngestionJob.org_id == org_id, IngestionJob.repository_id.in_(ids))
            .ext(distinct_on(IngestionJob.repository_id))
            .order_by(IngestionJob.repository_id, IngestionJob.created_at.desc())
        )
    }
    return [
        {
            "id": r.id, "github_repo_id": r.github_repo_id, "full_name": r.full_name,
            "default_branch": r.default_branch, "index_status": r.index_status,
            "last_indexed_sha": r.last_indexed_sha, "is_private": r.is_private, "source": r.source,
            "access_status": r.access_status,
            "auto_review_prs": r.auto_review_prs,
            "document_count": doc_counts.get(r.id, 0), "chunk_count": chunk_counts.get(r.id, 0),
            "last_job": last_jobs.get(r.id), "created_at": r.created_at,
        }
        for r in repos
    ]


def repo_view(db: Session, org_id: uuid.UUID, repo_id: uuid.UUID) -> dict[str, Any]:
    return next(r for r in list_repos(db, org_id) if r["id"] == repo_id)


def list_jobs(db: Session, org_id: uuid.UUID, repo_id: uuid.UUID | None, status: str | None,
              limit: int) -> list[dict[str, Any]]:
    reap_stuck_jobs(db, org_id=org_id)
    stmt = (
        select(IngestionJob, Repository.full_name)
        .join(
            Repository,
            (Repository.id == IngestionJob.repository_id) & (Repository.org_id == org_id),
        )
        .where(IngestionJob.org_id == org_id)
    )
    if repo_id is not None:
        stmt = stmt.where(IngestionJob.repository_id == repo_id)
    if status is not None:
        stmt = stmt.where(IngestionJob.status == status)
    rows = db.execute(stmt.order_by(IngestionJob.created_at.desc()).limit(limit)).all()
    return [
        {
            "id": j.id, "kind": j.kind, "status": j.status, "error": j.error,
            "attempts": j.attempts, "created_at": j.created_at, "started_at": j.started_at,
            "finished_at": j.finished_at, "repository_id": j.repository_id,
            "repo_full_name": name, "payload": _public_payload(j.payload),
        }
        for j, name in rows
    ]


def _public_payload(payload: dict[str, Any] | None) -> dict[str, Any]:
    """Job payload minus bulky path lists (kept as counts)."""
    out: dict[str, Any] = {}
    for k, v in (payload or {}).items():
        out[k] = {"count": len(v)} if k in ("paths", "removed") and isinstance(v, list) else v
    return out


def list_chunks(db: Session, org_id: uuid.UUID, repo_id: uuid.UUID, path: str | None,
                limit: int) -> list[dict[str, Any]]:
    repo = get_repo(db, org_id, repo_id)
    stmt = (
        select(Chunk, Document.path, Document.source_type)
        .join(Document, Document.id == Chunk.document_id)
        .where(
            Chunk.org_id == org_id, Document.org_id == org_id, Document.repository_id == repo.id
        )
    )
    if path:
        p = path.strip().lstrip("/")
        stmt = stmt.where(
            (Document.path == p) | Document.path.startswith(p.rstrip("/") + "/", autoescape=True)
        )
    rows = db.execute(stmt.order_by(Document.path, Chunk.start_line).limit(limit)).all()
    return [
        {
            "id": c.id, "path": dpath, "source_type": stype, "symbol": c.symbol,
            "start_line": c.start_line, "end_line": c.end_line,
            "embedding_model": c.embedding_model, "preview": c.text[:300],
        }
        for c, dpath, stype in rows
    ]
