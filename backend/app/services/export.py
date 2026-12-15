"""gitingest-style text export built from stored documents (org-scoped, read-only)."""
from __future__ import annotations

import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Chunk, Document, Repository

MAX_EXPORT_BYTES = 2_000_000
SEP = "=" * 16


def _normalize(paths: str | None) -> list[str]:
    return [p.strip().strip("/") for p in (paths or "").split(",") if p.strip().strip("/")]


def _matches(path: str, selectors: list[str]) -> bool:
    return not selectors or any(path == s or path.startswith(s + "/") for s in selectors)


def _reconstruct(db: Session, org_id: uuid.UUID, doc: Document) -> str:
    """Fallback for rows indexed before documents.content existed: order chunks by line and
    drop overlap (first chunk wins). Lossy only for blank lines between chunks."""
    lines: dict[int, str] = {}
    for c in db.scalars(
        select(Chunk).where(Chunk.org_id == org_id, Chunk.document_id == doc.id)
        .order_by(Chunk.start_line)
    ):
        for i, ln in enumerate(c.text.split("\n")):
            lines.setdefault(c.start_line + i, ln)
    if not lines:
        return ""
    return "\n".join(lines.get(n, "") for n in range(1, max(lines) + 1))


def _tree(paths: list[str]) -> str:
    root: dict = {}
    for p in paths:
        node = root
        for part in p.split("/"):
            node = node.setdefault(part, {})
    out: list[str] = []

    def walk(node: dict, prefix: str) -> None:
        items = sorted(node.items(), key=lambda kv: (not kv[1], kv[0]))
        for i, (name, child) in enumerate(items):
            last = i == len(items) - 1
            out.append(f"{prefix}{'`-- ' if last else '|-- '}{name}{'/' if child else ''}")
            walk(child, prefix + ("    " if last else "|   "))

    walk(root, "")
    return "\n".join(out)


def _numbered(text: str) -> str:
    lines = text.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    width = max(len(str(len(lines))), 3)
    return "\n".join(f"{i:>{width}} | {ln}" for i, ln in enumerate(lines, 1))


def build_export(db: Session, org_id: uuid.UUID, repo: Repository, paths: str | None) -> str:
    selectors = _normalize(paths)
    docs = [
        d for d in db.scalars(
            select(Document)
            .where(
                Document.org_id == org_id, Document.repository_id == repo.id,
                Document.source_type.in_(("code", "doc")),
            )
            .order_by(Document.path)
        )
        if _matches(d.path, selectors)
    ]
    sections: list[str] = []
    included: list[str] = []
    used = 0
    truncated = False
    for d in docs:
        text = d.content if d.content is not None else _reconstruct(db, org_id, d)
        section = f"{SEP}\nFILE: {d.path}\n{SEP}\n{_numbered(text)}\n"
        size = len(section.encode("utf-8"))
        if used + size > MAX_EXPORT_BYTES:
            truncated = True
            break
        used += size
        sections.append(section)
        included.append(d.path)

    header = [
        f"Repository: {repo.full_name}",
        f"Branch: {repo.default_branch}",
        f"Commit: {repo.last_indexed_sha or 'unknown'}",
        f"Files: {len(included)}",
        f"Approx tokens: {used // 4}",
    ]
    if truncated:
        header.append(
            f"NOTICE: output truncated at {MAX_EXPORT_BYTES} bytes; "
            f"{len(docs) - len(included)} file(s) omitted. Narrow the selection with ?paths="
        )
    parts = ["\n".join(header), "Directory structure:\n" + (_tree(included) or "(no files)")]
    return "\n\n".join(parts) + "\n\n" + "\n".join(sections)
