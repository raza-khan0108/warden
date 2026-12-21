"""GitHub webhook event handling (signature verification lives in the API layer).

push / issues / pull_request / issue_comment -> ingestion jobs. The repository lookup by
github_repo_id is deliberately GLOBAL (the verified event only carries GitHub's repo id);
after that, every query uses the matched row's own org_id.
"""
from __future__ import annotations

import logging
import re
import uuid
from typing import Any

from sqlalchemy import select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.models import IngestionJob, Repository
from app.services import chunking, pr_reviews
from app.services import repos as repo_svc
from app.services.github_app import GitHubError

log = logging.getLogger(__name__)

ZERO_SHA = "0" * 40
GITHUB_COMMIT_CAP = 20  # push payloads list at most 20 commits


class MalformedPayload(ValueError):
    pass


def _repo_id(payload: dict[str, Any]) -> int:
    try:
        return int(payload["repository"]["id"])
    except (KeyError, TypeError, ValueError):
        raise MalformedPayload("missing repository.id") from None


def _connected_repos(db: Session, github_repo_id: int) -> list[Repository]:
    # Documented global lookup: the same GitHub repo may be connected in several orgs.
    return list(
        db.scalars(
            select(Repository).where(
                Repository.github_repo_id == github_repo_id,
                Repository.access_status == "active",
                Repository.source == "installation",  # public_url repos have no webhooks
            )
        )
    )


def _queued_duplicate(db: Session, repo: Repository, kind: str, payload: dict[str, Any]) -> bool:
    queued = db.scalars(
        select(IngestionJob).where(
            IngestionJob.org_id == repo.org_id, IngestionJob.repository_id == repo.id,
            IngestionJob.kind == kind, IngestionJob.status == "queued",
        )
    )
    return any(j.payload == payload for j in queued)


def _insert_job_once(db: Session, repo: Repository, kind: str, payload: dict[str, Any],
                     delivery_id: str) -> IngestionJob | None:
    """INSERT ... ON CONFLICT DO NOTHING on the unique (repository_id, dedupe_key) index.

    Atomic: two concurrent identical deliveries race on the index, exactly one row wins and
    only the winner is enqueued. Returns the new job, or None if this delivery already ran.
    """
    stmt = (
        pg_insert(IngestionJob.__table__)
        .values(
            id=uuid.uuid4(), org_id=repo.org_id, repository_id=repo.id, kind=kind,
            status="queued", attempts=0, payload=payload, dedupe_key=delivery_id,
        )
        .on_conflict_do_nothing(
            index_elements=["repository_id", "dedupe_key"],
            index_where=text("dedupe_key IS NOT NULL"),
        )
        .returning(IngestionJob.id)
    )
    job_id = db.execute(stmt).scalar()
    db.commit()
    if job_id is None:
        return None
    job = db.scalar(
        select(IngestionJob).where(IngestionJob.id == job_id, IngestionJob.org_id == repo.org_id)
    )
    _dispatch(db, job)
    return job


def _dispatch(db: Session, job: IngestionJob) -> None:
    """Hand a committed job to Celery; a broker failure must not leave it queued forever."""
    from app.workers.tasks import run_ingestion_job  # local import avoids cycles

    try:
        run_ingestion_job.delay(str(job.id), str(job.org_id))
    except Exception:  # noqa: BLE001 - broker unavailable after the row was committed
        db.rollback()
        db.execute(
            update(IngestionJob)
            .where(IngestionJob.id == job.id, IngestionJob.org_id == job.org_id)
            # Free the dedupe key so a GitHub "Redeliver" (same delivery id) can enqueue again.
            .values(status="failed", error="could not hand the job to the worker queue",
                    dedupe_key=None)
        )
        db.commit()
        log.exception("failed to enqueue webhook job %s", job.id)


def _enqueue_dedup(db: Session, repo: Repository, kind: str, payload: dict[str, Any],
                   delivery_id: str | None = None) -> bool:
    if delivery_id:
        return _insert_job_once(db, repo, kind, payload, delivery_id) is not None
    # No delivery id (should not happen from GitHub): best-effort payload comparison.
    if _queued_duplicate(db, repo, kind, payload):
        return False
    repo_svc.enqueue(db, repo.org_id, repo.id, kind, payload)
    return True


def _indexable(path: str) -> bool:
    return isinstance(path, str) and bool(path) and chunking.should_skip(path, 0) is None


def _final_state(commits: list[dict[str, Any]]) -> tuple[set[str], set[str]]:
    """Replay commits in order; the last touch of a path decides present vs removed."""
    state: dict[str, bool] = {}  # path -> still present
    for c in commits:
        if not isinstance(c, dict):
            raise MalformedPayload("bad commit entry")
        for key in ("added", "modified"):
            for p in c.get(key) or []:
                state[p] = True
        for p in c.get("removed") or []:
            state[p] = False
    return ({p for p, v in state.items() if v}, {p for p, v in state.items() if not v})


def _from_compare(files: list[dict[str, Any]]) -> tuple[set[str], set[str]]:
    changed: set[str] = set()
    removed: set[str] = set()
    for f in files:
        path, status = f["path"], f.get("status")
        if status == "removed":
            removed.add(path)
            changed.discard(path)
        else:
            changed.add(path)
            removed.discard(path)
            if status == "renamed" and f.get("previous_path"):
                removed.add(f["previous_path"])
    return changed, removed


def _enqueue_full(db: Session, repo: Repository, sha: str, delivery_id: str | None) -> bool:
    if repo_svc.has_active_job(db, repo.org_id, repo.id):
        return False
    return _enqueue_dedup(db, repo, "full", {"sha": sha}, delivery_id)


def handle_push(db: Session, payload: dict[str, Any], delivery_id: str | None = None) -> str:
    ref, after, before = payload.get("ref"), payload.get("after"), payload.get("before")
    if not isinstance(ref, str) or not isinstance(after, str):
        raise MalformedPayload("missing ref/after")
    commits = payload.get("commits")
    if commits is not None and not isinstance(commits, list):
        raise MalformedPayload("bad commits")
    github_repo_id = _repo_id(payload)
    if payload.get("deleted") or after == ZERO_SHA:
        return "ignored"

    handled = False
    for repo in _connected_repos(db, github_repo_id):
        if ref != f"refs/heads/{repo.default_branch}":
            continue
        commits_l = commits or []
        truncated = (not commits_l) or len(commits_l) >= GITHUB_COMMIT_CAP
        changed: set[str] = set()
        removed: set[str] = set()
        if not truncated:
            changed, removed = _final_state(commits_l)
        elif isinstance(before, str) and before != ZERO_SHA:
            try:
                client = repo_svc.client_for_repo(db, repo.org_id, repo)
                changed, removed = _from_compare(client.compare(repo.full_name, before, after))
            except (GitHubError, repo_svc.RepoError, KeyError, TypeError) as exc:
                log.warning("push compare failed for repo %s: %s", repo.id, exc)
                if _enqueue_full(db, repo, after, delivery_id):
                    handled = True
                continue
        else:  # new branch / no base to compare with: reconcile everything
            if _enqueue_full(db, repo, after, delivery_id):
                handled = True
            continue

        paths = sorted(p for p in changed if _indexable(p))
        gone = sorted(p for p in removed if _indexable(p))
        if not paths and not gone:
            continue
        job_payload = {"sha": after, "paths": paths, "removed": gone}
        if _enqueue_dedup(db, repo, "incremental", job_payload, delivery_id):
            handled = True
    return "handled" if handled else "ignored"


def _number(obj: Any) -> int | None:
    try:
        n = int(obj["number"])
    except (KeyError, TypeError, ValueError):
        return None
    return n if n > 0 else None


def handle_issue_event(db: Session, event: str, payload: dict[str, Any],
                       delivery_id: str | None = None) -> str:
    github_repo_id = _repo_id(payload)
    extra: dict[str, Any] = {}
    if event == "pull_request":
        number = _number(payload.get("pull_request")) or _number(payload)
        extra = {"is_pr": True}
    else:
        issue = payload.get("issue")
        number = _number(issue)
        if isinstance(issue, dict) and "pull_request" in issue:
            extra = {"is_pr": True}
    if number is None:
        raise MalformedPayload("missing issue/PR number")

    review_head = _review_head(event, payload) if event == "pull_request" else None

    handled = False
    for repo in _connected_repos(db, github_repo_id):
        if _enqueue_dedup(db, repo, "issues", {"numbers": [number], **extra}, delivery_id):
            handled = True
        if review_head is not None and repo.auto_review_prs:
            if _auto_review(db, repo, number, review_head, payload):
                handled = True
        if event == "pull_request" and payload.get("action") == "closed":
            try:
                if pr_reviews.retire_for_closed_pr(db, repo.org_id, repo.id, number):
                    handled = True
            except Exception:  # noqa: BLE001 - must not fail the ingestion webhook
                db.rollback()
                log.exception("retiring reviews of closed PR failed for repo %s", repo.id)
    return "handled" if handled else "ignored"


REVIEW_ACTIONS = {"opened", "reopened", "synchronize", "ready_for_review"}
_SHA_RE = re.compile(r"[0-9a-f]{40}")


def _review_head(event: str, payload: dict[str, Any]) -> str | None:
    """Head SHA to review, or None when this pull_request event must not trigger a review
    (wrong action, draft, not open, or a head SHA that is not 40 hex chars)."""
    if event != "pull_request" or payload.get("action") not in REVIEW_ACTIONS:
        return None
    pr = payload.get("pull_request")
    if not isinstance(pr, dict) or pr.get("draft") is not False and pr.get("draft") is not None:
        return None
    if pr.get("state") != "open":
        return None
    head = pr.get("head")
    sha = head.get("sha") if isinstance(head, dict) else None
    if not isinstance(sha, str) or not _SHA_RE.fullmatch(sha.lower()):
        log.warning("pull_request event with invalid head sha ignored")
        return None
    return sha.lower()


def _auto_review(db: Session, repo: Repository, number: int, head_sha: str,
                 payload: dict[str, Any] | None = None) -> bool:
    """Create (once per SHA) and enqueue a review. A failed enqueue leaves the review `failed`
    with a fixed reason; a redelivery then re-enqueues it (see services/pr_reviews.py)."""
    pr = (payload or {}).get("pull_request")
    try:
        _, outcome = pr_reviews.submit(
            db, repo.org_id, repo, number, head_sha, "webhook",
            pr_reviews.parse_github_time(pr.get("updated_at") if isinstance(pr, dict) else None),
        )
    except Exception:  # noqa: BLE001 - review trouble must not fail the ingestion webhook
        db.rollback()
        log.exception("auto review request failed for repo %s", repo.id)
        return False
    return outcome in ("created", "requeued")
