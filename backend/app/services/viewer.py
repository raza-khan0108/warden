"""Code viewer: stored file content and lazily fetched, cached blame. Every query filters org_id."""

from __future__ import annotations

import logging
import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.models import BlameCache, Document, Integration, Repository
from app.services.chunking import language_for
from app.services.github_app import GitHubError, get_github_client

log = logging.getLogger(__name__)


class ViewerError(Exception):
    def __init__(self, status_code: int, detail: str):
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


def _repo(db: Session, org_id: uuid.UUID, repo_id: uuid.UUID) -> Repository:
    repo = db.scalar(
        select(Repository).where(Repository.id == repo_id, Repository.org_id == org_id)
    )
    if repo is None:
        raise ViewerError(404, "Repository not found")
    return repo


def _same_sha(a: str, b: str) -> bool:
    a, b = a.lower(), b.lower()
    return len(a) >= 7 and len(b) >= 7 and (a.startswith(b) or b.startswith(a))


def get_file(
    db: Session, org_id: uuid.UUID, repo_id: uuid.UUID, path: str, sha: str
) -> dict[str, Any]:
    repo = _repo(db, org_id, repo_id)
    doc = db.scalar(
        select(Document)
        .where(
            Document.org_id == org_id,
            Document.repository_id == repo.id,
            Document.path == path,
            Document.source_type.in_(("code", "doc")),
            Document.content.is_not(None),
        )
        .order_by(Document.source_type)  # 'code' sorts before 'doc'
    )
    if doc is None or doc.content is None:
        ext = db.scalar(
            select(Document).where(
                Document.org_id == org_id,
                Document.repository_id == repo.id,
                Document.path == path,
                Document.source_type.in_(("issue", "pr")),
                Document.url.is_not(None),
            )
        )
        if ext is not None and ext.url and ext.url.startswith("https://"):
            return {
                "path": ext.path, "sha": ext.commit_sha or repo.last_indexed_sha,
                "content": "", "language": None, "line_count": 0, "stale": False,
                "repo": repo.full_name, "source_type": ext.source_type, "url": ext.url,
                "title": ext.title,
            }
        raise ViewerError(404, "File not found")
    doc_sha = doc.commit_sha or repo.last_indexed_sha
    stale = doc_sha is None or not _same_sha(sha, doc_sha)
    language = (doc.meta or {}).get("language") or language_for(path)
    return {
        "path": doc.path,
        "sha": doc_sha,
        "content": doc.content,
        "language": language,
        "line_count": len(doc.content.splitlines()),
        "stale": stale,
        "repo": repo.full_name,
    }


def get_blame(
    db: Session, org_id: uuid.UUID, repo_id: uuid.UUID, path: str, sha: str
) -> dict[str, Any]:
    repo = _repo(db, org_id, repo_id)
    # Expand an abbreviated sha to the full indexed sha when it is a prefix of it.
    for known in (
        db.scalar(
            select(Document.commit_sha).where(
                Document.org_id == org_id,
                Document.repository_id == repo.id,
                Document.path == path,
                Document.commit_sha.is_not(None),
            )
        ),
        repo.last_indexed_sha,
    ):
        if known and len(sha) < len(known) and known.lower().startswith(sha.lower()):
            sha = known
            break
    sha = sha.lower()

    key = (
        BlameCache.org_id == org_id,
        BlameCache.repository_id == repo.id,
        BlameCache.commit_sha == sha,
        BlameCache.path == path,
    )
    cached = db.scalar(select(BlameCache.data).where(*key))
    if cached is not None:
        return {"path": path, "sha": sha, "ranges": cached, "cached": True}

    inst = db.scalar(
        select(Integration.installation_id).where(
            Integration.org_id == org_id, Integration.type == "github"
        )
    )
    if inst is None:
        raise ViewerError(409, "Organization has no GitHub integration")
    try:
        ranges = get_github_client(int(inst)).get_blame(repo.full_name, sha, path)
    except GitHubError as e:
        log.warning("blame fetch failed repo=%s status=%s", repo.id, e.status)
        raise ViewerError(502, "Could not fetch blame from GitHub") from None
    except Exception as e:  # noqa: BLE001
        log.warning("blame fetch failed repo=%s: %s", repo.id, type(e).__name__)
        raise ViewerError(502, "Could not fetch blame from GitHub") from None

    db.execute(
        insert(BlameCache)
        .values(org_id=org_id, repository_id=repo.id, commit_sha=sha, path=path, data=ranges)
        .on_conflict_do_nothing(constraint="uq_blame_cache_key")
    )
    db.commit()
    return {"path": path, "sha": sha, "ranges": ranges, "cached": False}
