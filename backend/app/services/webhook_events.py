"""GitHub webhook event handling (signature verification lives in the API layer).

push / issues / pull_request / issue_comment -> ingestion jobs. The repository lookup by
github_repo_id is deliberately GLOBAL (the verified event only carries GitHub's repo id);
after that, every query uses the matched row's own org_id.
"""
from __future__ import annotations

import logging
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import IngestionJob, Repository
from app.services import chunking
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
                Repository.github_repo_id == github_repo_id, Repository.access_status == "active"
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


def _enqueue_dedup(db: Session, repo: Repository, kind: str, payload: dict[str, Any]) -> bool:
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


def handle_push(db: Session, payload: dict[str, Any]) -> str:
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
                client = repo_svc.client_for_org(db, repo.org_id)
                changed, removed = _from_compare(client.compare(repo.full_name, before, after))
            except (GitHubError, repo_svc.RepoError, KeyError, TypeError) as exc:
                log.warning("push compare failed for repo %s: %s", repo.id, exc)
                if not repo_svc.has_active_job(db, repo.org_id, repo.id):
                    repo_svc.enqueue(db, repo.org_id, repo.id, "full", {"sha": after})
                    handled = True
                continue
        else:  # new branch / no base to compare with: reconcile everything
            if not repo_svc.has_active_job(db, repo.org_id, repo.id):
                repo_svc.enqueue(db, repo.org_id, repo.id, "full", {"sha": after})
                handled = True
            continue

        paths = sorted(p for p in changed if _indexable(p))
        gone = sorted(p for p in removed if _indexable(p))
        if not paths and not gone:
            continue
        job_payload = {"sha": after, "paths": paths, "removed": gone}
        if _enqueue_dedup(db, repo, "incremental", job_payload):
            handled = True
    return "handled" if handled else "ignored"


def _number(obj: Any) -> int | None:
    try:
        n = int(obj["number"])
    except (KeyError, TypeError, ValueError):
        return None
    return n if n > 0 else None


def handle_issue_event(db: Session, event: str, payload: dict[str, Any]) -> str:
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

    handled = False
    for repo in _connected_repos(db, github_repo_id):
        if _enqueue_dedup(db, repo, "issues", {"numbers": [number], **extra}):
            handled = True
    return "handled" if handled else "ignored"
