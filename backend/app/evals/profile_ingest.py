"""Ingestion profiler: index this repo (`git archive HEAD`) into a throwaway org with the REAL
local embedder and print seconds per phase.

    git archive --format=tar.gz --prefix=warden/ HEAD -o warden.tgz
    python -m app.evals.profile_ingest --tarball warden.tgz [--runs 2] [--allow-db]

Refuses to run unless the database name ends in `_test` (override: --allow-db, which still
cleans up its own org). The throwaway org is deleted on exit (cascades to every row).
Phases are measured by wrapping fetch / chunk / embed; "db" is the remainder.
"""
from __future__ import annotations

import argparse
import subprocess
import sys
import time
import uuid
from pathlib import Path

from sqlalchemy import delete, func, select

from app.config import get_settings
from app.db import SessionLocal, engine
from app.models import Chunk, Document, Organization, Repository
from app.services import ingest
from app.services.embeddings import get_embedder


class _LocalTarClient:
    def __init__(self, data: bytes):
        self._data = data

    def get_default_branch_sha(self, full_name: str, branch: str) -> str:
        return "profile-sha"

    def download_tarball(self, full_name: str, sha: str) -> bytes:
        return self._data


class _Timed:
    """Embedder wrapper accumulating embed seconds and texts."""

    def __init__(self, inner):
        self._inner = inner
        self.seconds = 0.0
        self.texts = 0

    @property
    def name(self) -> str:
        return self._inner.name

    @property
    def dim(self) -> int:
        return self._inner.dim

    def embed(self, texts, input_type="document"):
        t = time.perf_counter()
        try:
            return self._inner.embed(texts, input_type)
        finally:
            self.seconds += time.perf_counter() - t
            self.texts += len(texts)


def _make_tarball(path: str | None) -> bytes:
    if path:
        return Path(path).read_bytes()
    return subprocess.run(
        ["git", "archive", "--format=tar.gz", "--prefix=warden/", "HEAD"],
        check=True, capture_output=True,
    ).stdout


def _touch(data: bytes, target: str) -> bytes:
    import io
    import tarfile

    out = io.BytesIO()
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:*") as src, \
            tarfile.open(fileobj=out, mode="w:gz") as dst:
        for m in src:
            f = src.extractfile(m) if m.isfile() else None
            body = f.read() if f else None
            if body is not None and m.name.split("/", 1)[-1] == target:
                body += b"\n\ndef _profile_added():\n    return 42\n"
                m.size = len(body)
            dst.addfile(m, io.BytesIO(body) if body is not None else None)
    return out.getvalue()


def _one_run(db, org_id, repo_id, client, embedder) -> dict:
    timed = _Timed(embedder)
    acc = {"fetch": 0.0, "parse": 0.0}
    orig_iter, orig_chunk = ingest.iter_tarball, ingest.chunking.chunk_file_ex

    def iter_timed(data):
        it = orig_iter(data)
        while True:
            t = time.perf_counter()
            try:
                item = next(it)
            except StopIteration:
                acc["fetch"] += time.perf_counter() - t
                return
            acc["fetch"] += time.perf_counter() - t
            yield item

    def chunk_timed(*a, **k):
        t = time.perf_counter()
        try:
            return orig_chunk(*a, **k)
        finally:
            acc["parse"] += time.perf_counter() - t

    ingest.iter_tarball, ingest.chunking.chunk_file_ex = iter_timed, chunk_timed
    t0 = time.perf_counter()
    try:
        stats = ingest.ingest_repo(db, org_id, repo_id, sha="profile-sha", embedder=timed,
                                   client=client)
    finally:
        ingest.iter_tarball, ingest.chunking.chunk_file_ex = orig_iter, orig_chunk
    total = time.perf_counter() - t0
    fetch = acc["fetch"]
    out = {
        "fetch": fetch, "parse": acc["parse"], "embed": timed.seconds,
        "db": max(total - fetch - acc["parse"] - timed.seconds, 0.0), "total": total,
        "chunks": stats["chunks_created"], "embedded": timed.texts,
        "files_changed": stats["files_changed"], "files_ignored": stats["files_ignored"],
    }
    out["chunks_per_s"] = out["chunks"] / total if total else 0.0
    out["stats_timings"] = stats.get("timings")
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--tarball", help="prebuilt .tgz (default: git archive HEAD)")
    ap.add_argument("--runs", type=int, default=1, help="runs; 2nd+ are re-index of same commit")
    ap.add_argument("--touch", help="after the runs, append a function to this file in the tarball"
                    " and re-index (shows chunk reuse)")
    ap.add_argument("--allow-db", action="store_true", help="allow a non-_test database")
    args = ap.parse_args(argv)

    dbname = engine.url.database or ""
    if not dbname.endswith("_test") and not args.allow_db:
        print(f"refusing to run against database {dbname!r} (needs *_test or --allow-db)")
        return 2
    data = _make_tarball(args.tarball)
    embedder = get_embedder()
    print(f"embedder={embedder.name} env={get_settings().env} db={dbname} tarball={len(data)}B")
    client = _LocalTarClient(data)
    db = SessionLocal()
    org = Organization(name="profile", slug=f"profile-{uuid.uuid4().hex[:8]}")
    db.add(org)
    db.flush()
    repo = Repository(org_id=org.id, github_repo_id=1, full_name="profile/warden",
                      default_branch="main")
    db.add(repo)
    db.commit()
    org_id, repo_id = org.id, repo.id
    try:
        for i in range(1, args.runs + 1):
            r = _one_run(db, org_id, repo_id, client, embedder)
            label = "full index" if i == 1 else f"re-index #{i - 1} (same commit)"
            print(f"\n[{label}]")
            print(f"  fetch/tar   {r['fetch']:8.2f}s\n  parse+chunk {r['parse']:8.2f}s\n"
                  f"  embed       {r['embed']:8.2f}s\n  db write    {r['db']:8.2f}s\n"
                  f"  TOTAL       {r['total']:8.2f}s")
            print(f"  chunks={r['chunks']} embedded={r['embedded']} files_changed="
                  f"{r['files_changed']} ignored={r['files_ignored']} "
                  f"chunks/s={r['chunks_per_s']:.2f}")
            if r["stats_timings"]:
                print(f"  stats.timings={r['stats_timings']}")
        if args.touch:
            client._data = _touch(data, args.touch)
            r = _one_run(db, org_id, repo_id, client, embedder)
            print(f"\n[re-index after editing {args.touch}]")
            print(f"  embed {r['embed']:.2f}s  total {r['total']:.2f}s  chunks={r['chunks']} "
                  f"embedded={r['embedded']} files_changed={r['files_changed']}")
    finally:
        db.rollback()
        db.execute(delete(Organization).where(Organization.id == org_id))
        db.commit()
        left = db.scalar(select(func.count()).select_from(Chunk).where(Chunk.org_id == org_id))
        left += db.scalar(select(func.count()).select_from(Document)
                          .where(Document.org_id == org_id))
        print(f"\ncleanup: throwaway org deleted, leftover rows={left}")
        db.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
