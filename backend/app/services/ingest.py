"""Repository ingestion: tarball -> documents -> symbol chunks -> embeddings.

Every query filters by org_id. Re-running on unchanged content is a no-op (content_hash).
All GitHub access is read-only via the installation-scoped client.
"""
from __future__ import annotations

import hashlib
import io
import json
import logging
import tarfile
import tempfile
import time
import uuid
from collections.abc import Iterator
from typing import Any, BinaryIO

from sqlalchemy import delete, insert, select, update
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import Chunk, Document, Repository
from app.services import chunking
from app.services.embeddings import Embedder, get_embedder
from app.services.github_app import GitHubClient

log = logging.getLogger(__name__)

COMMIT_EVERY = 25
MAX_DIFF_CHARS = 2_000_000
MAX_REPORTED_PATHS = 50


class IngestError(RuntimeError):
    """Permanent configuration/data problem (not worth retrying)."""


# ------------------------------------------------------------------- helpers

def sha256_hex(data: bytes | str) -> str:
    if isinstance(data, str):
        data = data.encode("utf-8")
    return hashlib.sha256(data).hexdigest()


def _get_repo(db: Session, org_id: uuid.UUID, repository_id: uuid.UUID) -> Repository:
    repo = db.scalar(
        select(Repository).where(Repository.id == repository_id, Repository.org_id == org_id)
    )
    if repo is None:
        raise IngestError("repository not found in this organization")
    return repo


def _require_active(repo: Repository) -> None:
    if repo.access_status != "active":
        raise IngestError(
            f"repository access is {repo.access_status}; reinstall or re-grant the GitHub App "
            "to resume indexing"
        )


def _client_for(db: Session, org_id: uuid.UUID, repo: Repository) -> GitHubClient:
    """Per-repo client choice lives in repos.client_for_repo (public_url -> public client)."""
    from app.services.repos import RepoError, client_for_repo  # local: repos imports jobs

    try:
        return client_for_repo(db, org_id, repo)
    except RepoError:
        raise IngestError("organization has no GitHub integration") from None


def _set_status(db: Session, org_id: uuid.UUID, repo: Repository, status: str,
                sha: str | None = None) -> None:
    values: dict[str, Any] = {"index_status": status}
    if sha is not None:
        values["last_indexed_sha"] = sha
    db.execute(
        update(Repository)
        .where(Repository.id == repo.id, Repository.org_id == org_id)
        .values(**values)
    )
    db.commit()
    db.refresh(repo)


def refresh_github_privacy(db: Session, org_id: uuid.UUID, repo: Repository,
                           client: GitHubClient) -> None:
    """Best-effort sync of GitHub's private flag on every (re)index, not just first connect.

    GitHub private -> github_private and is_private both True. GitHub public -> only
    github_private flips; is_private is left alone so an owner's force-private survives and a
    repo never silently becomes public. Failures are logged and ignored (flags stay as they
    are, which is the fail-closed state).

    public_url repos have no installation: GET /repos/{owner}/{name} through the public client;
    if it is no longer public, indexing is refused.
    """
    if repo.source == "public_url":
        try:
            data = client.get_repo(repo.full_name)
        except Exception as exc:  # noqa: BLE001 - the download will surface a real failure
            log.warning("public refresh failed for repo %s: %s", repo.id, type(exc).__name__)
            return
        if data.get("private") is not False:
            db.execute(
                update(Repository).where(Repository.id == repo.id, Repository.org_id == org_id)
                .values(github_private=True, is_private=True)
            )
            db.commit()
            raise IngestError("repository is no longer public; it cannot be indexed by link")
        return
    try:
        match = next(
            (r for r in client.list_installation_repos()
             if int(r["id"]) == repo.github_repo_id), None,
        )
    except Exception as exc:  # noqa: BLE001 - never block indexing on a refresh
        log.warning("privacy refresh failed for repo %s: %s", repo.id, type(exc).__name__)
        return
    if match is None or "private" not in match:
        return
    gh_private = bool(match["private"])
    values: dict[str, Any] = {"github_private": gh_private}
    if gh_private:
        values["is_private"] = True
    db.execute(
        update(Repository).where(Repository.id == repo.id, Repository.org_id == org_id)
        .values(**values)
    )
    db.commit()
    db.refresh(repo)


def iter_tarball(data: bytes | BinaryIO) -> Iterator[tuple[str, int, bytes | None]]:
    """Yield (path, size, content) for regular files, top-level directory stripped.

    `data` is the archive bytes or a seekable binary file (preferred: nothing held in memory).
    content is None when the declared size already exceeds the ingest limit (not read).
    """
    limit = get_settings().ingest_max_file_bytes
    fileobj = io.BytesIO(data) if isinstance(data, bytes | bytearray) else data
    with tarfile.open(fileobj=fileobj, mode="r:*") as tf:
        for m in tf:
            if not m.isfile():
                continue
            parts = [p for p in m.name.split("/") if p not in ("", ".")]
            if len(parts) < 2 or ".." in parts:
                continue
            path = "/".join(parts[1:])
            if m.size > limit:
                yield path, m.size, None
                continue
            f = tf.extractfile(m)
            yield path, m.size, (f.read() if f else b"")


def _embed_input(path: str, c: chunking.Chunk) -> str:
    head = f"{path}" + (f" :: {c.symbol}" if c.symbol else "")
    return f"{head}\n{c.text}"


def chunk_hash(embed_input: str, model: str) -> str:
    """Identity of a vector: same text + same model => same vector, so it can be reused."""
    return sha256_hex(f"{model}\x00{embed_input}")


class ChunkWriter:
    """Queues documents' chunks and flushes them with ONE embedder.embed call.

    flush(): work out which chunks already have a vector (same content_hash for this org and
    these documents), embed only the rest in one call (a provider failure raises before any
    row is touched, so existing chunks stay intact; callers roll back), then for each
    document delete its old chunks and bulk-insert the new ones. Always flush before
    db.commit.
    """

    def __init__(self, db: Session, org_id: uuid.UUID, embedder: Embedder):
        self.db = db
        self.org_id = org_id
        self.embedder = embedder
        self._queue: list[tuple[Document, str, list[chunking.Chunk], dict[str, Any] | None]] = []
        self.embed_seconds = 0.0
        self.db_seconds = 0.0
        self.chunks_embedded = 0
        self.chunks_reused = 0

    def __len__(self) -> int:
        return len(self._queue)

    def add(self, doc: Document, path: str, chunks: list[chunking.Chunk],
            extra_meta: dict[str, Any] | None = None) -> int:
        self._queue.append((doc, path, chunks, extra_meta))
        return len(chunks)

    def _existing_vectors(self, doc_ids: list[uuid.UUID]) -> dict[str, Any]:
        rows = self.db.execute(
            select(Chunk.content_hash, Chunk.embedding).where(
                Chunk.org_id == self.org_id,
                Chunk.document_id.in_(doc_ids),
                Chunk.embedding_model == self.embedder.name,
                Chunk.content_hash.is_not(None),
                Chunk.embedding.is_not(None),
            )
        )
        return {h: v for h, v in rows}

    def flush(self) -> None:
        if not self._queue:
            return
        t_db = time.perf_counter()
        name = self.embedder.name
        inputs = [
            [_embed_input(path, c) for c in chunks] for _, path, chunks, _ in self._queue
        ]
        hashes = [[chunk_hash(t, name) for t in row] for row in inputs]
        known = self._existing_vectors([doc.id for doc, *_ in self._queue])
        todo: dict[str, str] = {}  # hash -> text, deduplicated, insertion ordered
        for row_in, row_h in zip(inputs, hashes, strict=True):
            for text, h in zip(row_in, row_h, strict=True):
                if h not in known and h not in todo:
                    todo[h] = text
        self.db_seconds += time.perf_counter() - t_db
        if todo:
            t_embed = time.perf_counter()
            try:
                vectors = self.embedder.embed(list(todo.values()))
            finally:
                self.embed_seconds += time.perf_counter() - t_embed
            if len(vectors) != len(todo):
                raise RuntimeError("embedder returned wrong number of vectors")
            fresh = dict(zip(todo.keys(), vectors, strict=True))
        else:
            fresh = {}
        t_db = time.perf_counter()
        total = sum(len(r) for r in hashes)
        self.chunks_embedded += len(fresh)
        self.chunks_reused += total - len(fresh)
        for (doc, _path, chunks, extra_meta), row_h in zip(self._queue, hashes, strict=True):
            self.db.execute(
                delete(Chunk).where(Chunk.org_id == self.org_id, Chunk.document_id == doc.id)
            )
            if not chunks:
                continue
            self.db.execute(
                insert(Chunk),
                [
                    {
                        "org_id": self.org_id,
                        "document_id": doc.id,
                        "text": c.text,
                        "symbol": c.symbol,
                        "start_line": c.start_line,
                        "end_line": c.end_line,
                        "embedding": fresh[h] if h in fresh else known[h],
                        "embedding_model": name,
                        "content_hash": h,
                        "meta": {**c.meta, **(extra_meta or {})},
                    }
                    for c, h in zip(chunks, row_h, strict=True)
                ],
            )
        self._queue.clear()
        self.db_seconds += time.perf_counter() - t_db


def _stale_document_ids(db: Session, org_id: uuid.UUID, repository_id: uuid.UUID,
                        embedder: Embedder) -> set[uuid.UUID]:
    """Documents with any chunk embedded by a different model (or none): must be re-embedded
    even when the content is unchanged, e.g. after switching from the fake to Voyage."""
    rows = db.scalars(
        select(Chunk.document_id)
        .join(Document, Document.id == Chunk.document_id)
        .where(
            Chunk.org_id == org_id,
            Document.org_id == org_id,
            Document.repository_id == repository_id,
            (Chunk.embedding_model.is_(None)) | (Chunk.embedding_model != embedder.name),
        )
        .distinct()
    )
    return set(rows)


def _delete_documents(db: Session, org_id: uuid.UUID, repository_id: uuid.UUID,
                      docs: list[Document]) -> None:
    ids = [d.id for d in docs]
    if not ids:
        return
    db.execute(delete(Chunk).where(Chunk.org_id == org_id, Chunk.document_id.in_(ids)))
    db.execute(
        delete(Document).where(
            Document.org_id == org_id, Document.repository_id == repository_id,
            Document.id.in_(ids),
        )
    )


# --------------------------------------------------------------------- code

def ingest_repo(
    db: Session,
    org_id: uuid.UUID,
    repository_id: uuid.UUID,
    sha: str | None = None,
    paths: list[str] | None = None,
    removed: list[str] | None = None,
    kind: str | None = None,
    *,
    embedder: Embedder | None = None,
    client: GitHubClient | None = None,
    mark_failed: bool = True,
) -> dict[str, Any]:
    """Index a repository at `sha` (default: head of the default branch).

    kind 'full' (default): reconcile the whole tree. kind 'incremental': only `paths`
    are (re)processed and `removed` paths deleted. Returns a stats dict.
    """
    kind = kind or ("incremental" if (paths is not None or removed) else "full")
    if kind not in ("full", "incremental"):
        raise IngestError(f"unsupported ingest kind {kind!r}")
    repo = _get_repo(db, org_id, repository_id)
    _require_active(repo)
    _set_status(db, org_id, repo, "indexing")
    try:
        client = client or _client_for(db, org_id, repo)
        embedder = embedder or get_embedder()
        refresh_github_privacy(db, org_id, repo, client)
        sha = sha or client.get_default_branch_sha(repo.full_name, repo.default_branch)
        stats = _ingest_tree(db, org_id, repo, client, embedder, sha, kind, paths, removed)
    except Exception:
        db.rollback()
        if mark_failed:
            _set_status(db, org_id, repo, "failed")
        raise
    _set_status(db, org_id, repo, "ready", sha=sha)
    return stats


def _ingest_tree(
    db: Session, org_id: uuid.UUID, repo: Repository, client: GitHubClient, embedder: Embedder,
    sha: str, kind: str, paths: list[str] | None, removed: list[str] | None,
) -> dict[str, Any]:
    t_start = time.perf_counter()
    # Spool the archive to a temp file (removed on close, also on error); never held in memory.
    with tempfile.TemporaryFile(prefix="warden-tarball-") as tmp:
        streamer = getattr(client, "download_tarball_to", None)
        if streamer is not None:
            streamer(repo.full_name, sha, tmp)
        else:  # minimal clients (e.g. the eval profiler's) that only expose the bytes API
            tmp.write(client.download_tarball(repo.full_name, sha))
        tmp.seek(0)
        fetch_s = time.perf_counter() - t_start
        return _ingest_tarball_file(
            db, org_id, repo, embedder, sha, kind, paths, removed, tmp, t_start, fetch_s
        )


def _ingest_tarball_file(
    db: Session, org_id: uuid.UUID, repo: Repository, embedder: Embedder,
    sha: str, kind: str, paths: list[str] | None, removed: list[str] | None,
    tarball: BinaryIO, t_start: float, fetch_s: float,
) -> dict[str, Any]:
    parse_s = 0.0
    incremental = kind == "incremental"
    wanted = set(paths or []) if incremental else None
    stats: dict[str, Any] = {
        "kind": kind, "sha": sha, "files_seen": 0, "files_changed": 0, "files_added": 0,
        "files_skipped": 0, "files_unchanged": 0, "files_ignored": 0, "chunks_created": 0,
        "files_deleted": 0, "parse_errors": [],
    }
    existing = {
        d.path: d
        for d in db.scalars(
            select(Document).where(
                Document.org_id == org_id,
                Document.repository_id == repo.id,
                Document.source_type.in_(("code", "doc")),
            )
        )
    }
    stale = _stale_document_ids(db, org_id, repo.id, embedder)
    kept: set[str] = set()  # paths present in the tree and eligible for indexing
    seen: set[str] = set()
    pending = 0
    writer = ChunkWriter(db, org_id, embedder)

    entries = iter_tarball(tarball)
    while True:
        t_it = time.perf_counter()
        entry = next(entries, None)
        fetch_s += time.perf_counter() - t_it
        if entry is None:
            break
        path, size, content = entry
        if wanted is not None and path not in wanted:
            continue
        seen.add(path)
        stats["files_seen"] += 1
        if chunking.should_skip(path, size, content) or content is None:
            stats["files_skipped"] += 1
            stats["files_ignored"] += 1
            continue
        kept.add(path)
        digest = sha256_hex(content)
        doc = existing.get(path)
        if doc is not None and doc.content_hash == digest and doc.id in stale:
            # Same bytes, but chunks were embedded by another model: re-embed, no version bump.
            text = chunking.decode_text(content)
            if text is not None:
                doc.content = text
                doc.commit_sha = sha
                t_p = time.perf_counter()
                res = chunking.chunk_file_ex(path, text)
                parse_s += time.perf_counter() - t_p
                stats["chunks_created"] += writer.add(doc, path, res.chunks)
                stats["files_reembedded"] = stats.get("files_reembedded", 0) + 1
                pending += 1
                if pending >= COMMIT_EVERY:
                    writer.flush()
                    db.commit()
                    pending = 0
                continue
        if doc is not None and doc.content_hash == digest:
            stats["files_skipped"] += 1
            stats["files_unchanged"] += 1
            if doc.content is None:  # backfill rows indexed before the content column existed
                doc.content = chunking.decode_text(content)
            if doc.commit_sha != sha:
                doc.commit_sha = sha  # same bytes at a newer commit; not a new version
            continue
        text = chunking.decode_text(content)
        if text is None:  # unreachable after should_skip; defensive
            stats["files_skipped"] += 1
            stats["files_ignored"] += 1
            kept.discard(path)
            continue
        t_p = time.perf_counter()
        res = chunking.chunk_file_ex(path, text)
        parse_s += time.perf_counter() - t_p
        if res.parse_error and len(stats["parse_errors"]) < MAX_REPORTED_PATHS:
            stats["parse_errors"].append(path)
        if doc is None:
            doc = Document(
                org_id=org_id, repository_id=repo.id, source_type=chunking.source_type_for(path),
                path=path, commit_sha=sha, content_hash=digest, version=1, content=text,
                meta={"language": chunking.language_for(path), "size": size},
            )
            db.add(doc)
            db.flush()
            stats["files_added"] += 1
        else:
            doc.content_hash = digest
            doc.content = text
            doc.commit_sha = sha
            doc.version = (doc.version or 1) + 1
            doc.meta = {"language": chunking.language_for(path), "size": size}
        stats["chunks_created"] += writer.add(doc, path, res.chunks)
        stats["files_changed"] += 1
        pending += 1
        if pending >= COMMIT_EVERY:
            writer.flush()
            db.commit()
            pending = 0

    writer.flush()
    if incremental:
        gone = set(removed or []) | ((wanted or set()) - kept)
        victims = [existing[p] for p in gone if p in existing]
    else:
        victims = [d for p, d in existing.items() if p not in kept]
    _delete_documents(db, org_id, repo.id, victims)
    stats["files_deleted"] = len(victims)
    db.commit()
    total_s = time.perf_counter() - t_start
    stats["chunks_embedded"] = writer.chunks_embedded
    stats["chunks_reused"] = writer.chunks_reused
    stats["timings"] = {
        "fetch": round(fetch_s, 3), "parse": round(parse_s, 3),
        "embed": round(writer.embed_seconds, 3),
        "db": round(max(total_s - fetch_s - parse_s - writer.embed_seconds, 0.0), 3),
        "total": round(total_s, 3),
    }
    return stats


# -------------------------------------------------------------- issues / PRs

def _login(obj: dict | None) -> str | None:
    return (obj or {}).get("login")


def _comment_view(c: dict) -> dict[str, Any]:
    return {
        "id": c.get("id"),
        "author": _login(c.get("user")),
        "body": c.get("body") or "",
        "created_at": c.get("created_at"),
    }


def _compose(title: str, body: str, comments: list[dict[str, Any]]) -> list[tuple[str, dict, str]]:
    """Sections (kind, meta, text) in reading order."""
    secs: list[tuple[str, dict, str]] = [("body", {}, f"{title}\n\n{body}".rstrip())]
    for c in comments:
        head = f"Comment by {c['author'] or 'unknown'}"
        secs.append(("comment", {"comment_id": c["id"], "author": c["author"]},
                     f"{head}\n{c['body']}".rstrip()))
    return secs


def _section_chunks(sections: list[tuple[str, dict, str]]) -> list[chunking.Chunk]:
    """Line windows per section; line numbers index the concatenation of all sections."""
    out: list[chunking.Chunk] = []
    offset = 0
    for kind, meta, text in sections:
        n_lines = text.count("\n") + 1
        for c in chunking.window_chunks(text):
            c.start_line += offset
            c.end_line += offset
            c.meta = {"kind": kind, **meta}
            out.append(c)
        offset += n_lines
    return out


def ingest_issues_prs(
    db: Session,
    org_id: uuid.UUID,
    repository_id: uuid.UUID,
    since: str | None = None,
    numbers: list[int] | None = None,
    *,
    embedder: Embedder | None = None,
    client: GitHubClient | None = None,
) -> dict[str, Any]:
    repo = _get_repo(db, org_id, repository_id)
    _require_active(repo)
    client = client or _client_for(db, org_id, repo)
    embedder = embedder or get_embedder()
    refresh_github_privacy(db, org_id, repo, client)
    stale = _stale_document_ids(db, org_id, repo.id, embedder)
    wanted = set(numbers) if numbers else None
    stats: dict[str, Any] = {
        "kind": "issues", "issues_seen": 0, "prs_seen": 0, "documents_changed": 0,
        "documents_unchanged": 0, "chunks_created": 0,
    }
    writer = ChunkWriter(db, org_id, embedder)
    queued = 0
    items: list[tuple[str, dict]] = [
        ("issue", i) for i in client.list_issues(repo.full_name, since)
    ]
    items += [("pr", p) for p in client.list_pulls(repo.full_name, since)]

    for source_type, item in items:
        number = item["number"]
        if wanted is not None and number not in wanted:
            continue
        stats["issues_seen" if source_type == "issue" else "prs_seen"] += 1
        title = item.get("title") or ""
        body = item.get("body") or ""
        comments = [_comment_view(c) for c in client.list_issue_comments(repo.full_name, number)]
        diff = None
        if source_type == "pr":
            diff = (client.get_pr_diff(repo.full_name, number) or "")[:MAX_DIFF_CHARS]
        labels = sorted(
            (lb.get("name") if isinstance(lb, dict) else str(lb)) for lb in item.get("labels") or []
        )
        state = item.get("state")
        digest = sha256_hex(
            json.dumps([title, body, comments, diff, state, labels], sort_keys=True,
                       ensure_ascii=False)
        )
        path = f"{'issues' if source_type == 'issue' else 'pulls'}/{number}"
        doc = db.scalar(
            select(Document).where(
                Document.org_id == org_id, Document.repository_id == repo.id,
                Document.source_type == source_type, Document.path == path,
            )
        )
        if doc is not None and doc.content_hash == digest:
            if doc.id in stale:  # same content, chunks embedded by another model: re-embed
                chunks = _section_chunks(_compose(title, body, comments))
                stats["chunks_created"] += writer.add(doc, path, chunks)
                stats["documents_reembedded"] = stats.get("documents_reembedded", 0) + 1
                queued += 1
                if queued >= COMMIT_EVERY:
                    writer.flush()
                    db.commit()
                    queued = 0
                continue
            stats["documents_unchanged"] += 1
            continue
        meta: dict[str, Any] = {
            "number": number, "state": state, "author": _login(item.get("user")),
            "labels": labels, "comments": comments,
            "created_at": item.get("created_at"), "updated_at": item.get("updated_at"),
        }
        if source_type == "pr":
            meta["merged"] = bool(item.get("merged_at"))
            meta["draft"] = bool(item.get("draft"))
        fields = dict(
            url=item.get("html_url"), content_hash=digest, title=title, body=body, diff=diff,
            meta=meta,
        )
        if doc is None:
            doc = Document(org_id=org_id, repository_id=repo.id, source_type=source_type,
                           path=path, version=1, **fields)
            db.add(doc)
            db.flush()
        else:
            for k, v in fields.items():
                setattr(doc, k, v)
            doc.version = (doc.version or 1) + 1
        chunks = _section_chunks(_compose(title, body, comments))
        stats["chunks_created"] += writer.add(doc, path, chunks)
        stats["documents_changed"] += 1
        queued += 1
        if queued >= COMMIT_EVERY:
            writer.flush()
            db.commit()
            queued = 0
    try:
        writer.flush()
    except Exception:
        db.rollback()  # embed failed: drop uncommitted doc edits, keep existing chunks
        raise
    db.commit()
    return stats
