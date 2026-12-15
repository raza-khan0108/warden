import io
import tarfile

import pytest
from sqlalchemy import func, select

from app.models import Chunk, Document, Repository
from app.services.embeddings import EmbeddingError, FakeEmbedder
from app.services.github_app import GitHubError, set_fake_github_data
from app.services.ingest import ingest_issues_prs, ingest_repo

PY = "import os\n\n\ndef alpha():\n    return 1\n\n\ndef beta():\n    return 2\n"


def make_tar(files: dict[str, bytes | str], top: str = "acme-app-abc123") -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for name, content in files.items():
            data = content.encode() if isinstance(content, str) else content
            ti = tarfile.TarInfo(f"{top}/{name}")
            ti.size = len(data)
            tf.addfile(ti, io.BytesIO(data))
    return buf.getvalue()


def install(full_name="acme/app", **tars: dict):
    set_fake_github_data(
        {
            "branches": {full_name: {"main": "sha1"}},
            "tarballs": {f"{full_name}@{sha}": make_tar(files) for sha, files in tars.items()},
        }
    )


@pytest.fixture
def setup(db, make_user, make_org, make_repo):
    org = make_org(make_user())
    return org, make_repo(org)


def counts(db, org):
    return (
        db.scalar(select(func.count()).select_from(Document).where(Document.org_id == org.id)),
        db.scalar(select(func.count()).select_from(Chunk).where(Chunk.org_id == org.id)),
    )


BASE = {
    "src/a.py": PY,
    "README.md": "# Hi\n\nSome docs\n",
    "package-lock.json": "{}",
    "node_modules/x.js": "x",
    "img.bin": b"\x00\x01\x02",
    "conf.yaml": "a: 1\n",
}


def test_full_ingest(db, setup):
    org, repo = setup
    install(sha1=BASE)
    stats = ingest_repo(db, org.id, repo.id, kind="full")
    assert stats["files_seen"] == 6
    assert stats["files_changed"] == 3 and stats["files_skipped"] == 3
    assert stats["chunks_created"] == 5  # a.py: 3, README: 1, conf.yaml: 1
    docs = {d.path: d for d in db.scalars(select(Document).where(Document.org_id == org.id))}
    assert set(docs) == {"src/a.py", "README.md", "conf.yaml"}
    assert docs["README.md"].source_type == "doc" and docs["src/a.py"].source_type == "code"
    assert docs["src/a.py"].commit_sha == "sha1" and docs["src/a.py"].version == 1
    assert docs["src/a.py"].repository_id == repo.id
    ch = db.scalars(
        select(Chunk).where(Chunk.document_id == docs["src/a.py"].id).order_by(Chunk.start_line)
    ).all()
    assert [(c.symbol, c.start_line, c.end_line) for c in ch] == [
        (None, 1, 1), ("alpha", 4, 5), ("beta", 8, 9),
    ]
    assert all(c.embedding_model == "fake-hash-768" and c.org_id == org.id for c in ch)
    assert len(ch[0].embedding) == 768
    db.refresh(repo)
    assert repo.index_status == "ready" and repo.last_indexed_sha == "sha1"


def test_second_run_is_noop(db, setup):
    org, repo = setup
    install(sha1=BASE)
    ingest_repo(db, org.id, repo.id)
    before = counts(db, org)
    ids = set(db.scalars(select(Chunk.id).where(Chunk.org_id == org.id)))
    stats = ingest_repo(db, org.id, repo.id)
    assert stats["files_changed"] == 0 and stats["chunks_created"] == 0
    assert stats["files_unchanged"] == 3
    assert counts(db, org) == before
    assert set(db.scalars(select(Chunk.id).where(Chunk.org_id == org.id))) == ids


def test_changed_file_rechunks_only_that_file(db, setup):
    org, repo = setup
    install(sha1=BASE)
    ingest_repo(db, org.id, repo.id)
    readme_chunk_ids = set(
        db.scalars(
            select(Chunk.id).join(Document).where(Document.path == "README.md",
                                                   Document.org_id == org.id)
        )
    )
    new = dict(BASE, **{"src/a.py": PY + "\n\ndef gamma():\n    return 3\n"})
    install(sha1=BASE, sha2=new)
    stats = ingest_repo(db, org.id, repo.id, sha="sha2")
    assert stats["files_changed"] == 1 and stats["files_added"] == 0
    doc = db.scalar(select(Document).where(Document.path == "src/a.py", Document.org_id == org.id))
    assert doc.version == 2 and doc.commit_sha == "sha2"
    syms = set(db.scalars(select(Chunk.symbol).where(Chunk.document_id == doc.id)))
    assert "gamma" in syms
    kept = set(
        db.scalars(
            select(Chunk.id).join(Document).where(Document.path == "README.md",
                                                   Document.org_id == org.id)
        )
    )
    assert kept == readme_chunk_ids
    readme = db.scalar(select(Document).where(Document.path == "README.md"))
    assert readme.version == 1 and readme.commit_sha == "sha2"
    db.refresh(repo)
    assert repo.last_indexed_sha == "sha2"


def test_removed_file_deleted_and_new_added(db, setup):
    org, repo = setup
    install(sha1=BASE)
    ingest_repo(db, org.id, repo.id)
    new = {k: v for k, v in BASE.items() if k != "conf.yaml"}
    new["src/b.go"] = "package b\n\nfunc F() {}\n"
    install(sha2=new)
    stats = ingest_repo(db, org.id, repo.id, sha="sha2")
    assert stats["files_deleted"] == 1 and stats["files_added"] == 1
    paths = set(db.scalars(select(Document.path).where(Document.org_id == org.id)))
    assert paths == {"src/a.py", "README.md", "src/b.go"}
    orphan = db.scalar(
        select(func.count()).select_from(Chunk).where(
            Chunk.org_id == org.id,
            ~Chunk.document_id.in_(select(Document.id).where(Document.org_id == org.id)),
        )
    )
    assert orphan == 0


def test_incremental_only_listed_paths(db, setup):
    org, repo = setup
    install(sha1=BASE)
    ingest_repo(db, org.id, repo.id)
    new = dict(BASE, **{
        "src/a.py": PY + "\ndef delta():\n    pass\n",
        "README.md": "# changed\n",
        "src/new.py": "def n():\n    pass\n",
    })
    install(sha2=new)
    stats = ingest_repo(
        db, org.id, repo.id, sha="sha2", paths=["src/a.py", "src/new.py"],
        removed=["conf.yaml"], kind="incremental",
    )
    assert stats["files_changed"] == 2 and stats["files_deleted"] == 1
    paths = {d.path: d for d in db.scalars(select(Document).where(Document.org_id == org.id))}
    assert set(paths) == {"src/a.py", "README.md", "src/new.py"}
    assert paths["README.md"].version == 1  # not touched even though content differs
    assert paths["src/a.py"].version == 2


def test_incremental_path_missing_from_tarball_is_deleted(db, setup):
    org, repo = setup
    install(sha1=BASE)
    ingest_repo(db, org.id, repo.id)
    install(sha2={k: v for k, v in BASE.items() if k != "src/a.py"})
    ingest_repo(db, org.id, repo.id, sha="sha2", paths=["src/a.py"], kind="incremental")
    assert db.scalar(select(Document).where(Document.path == "src/a.py")) is None


def test_failure_marks_failed_and_keeps_old_sha(db, setup):
    org, repo = setup
    install(sha1=BASE)
    ingest_repo(db, org.id, repo.id)
    with pytest.raises(GitHubError):
        ingest_repo(db, org.id, repo.id, sha="missing")
    db.refresh(repo)
    assert repo.index_status == "failed" and repo.last_indexed_sha == "sha1"


def test_embedding_failure_keeps_existing_chunks(db, setup):
    org, repo = setup
    install(sha1=BASE, sha2=dict(BASE, **{"src/a.py": "def z():\n    pass\n"}))
    ingest_repo(db, org.id, repo.id)
    before = counts(db, org)

    class Boom(FakeEmbedder):
        def embed(self, texts, input_type="document"):
            raise EmbeddingError("down")

    with pytest.raises(EmbeddingError):
        ingest_repo(db, org.id, repo.id, sha="sha2", embedder=Boom())
    assert counts(db, org) == before
    db.refresh(repo)
    assert repo.index_status == "failed"


def test_cross_org_isolation(db, make_user, make_org, make_repo):
    a, b = make_org(make_user()), make_org(make_user())
    ra, rb = make_repo(a), make_repo(b, full_name="other/thing")
    install(sha1=BASE)
    ingest_repo(db, a.id, ra.id)
    na = counts(db, a)
    # org B cannot ingest into org A's repository
    with pytest.raises(Exception, match="not found"):
        ingest_repo(db, b.id, ra.id)
    with pytest.raises(Exception, match="not found"):
        ingest_issues_prs(db, b.id, ra.id)
    assert counts(db, a) == na and counts(db, b) == (0, 0)
    db.refresh(ra)
    assert ra.index_status == "ready"
    # B ingesting its own repo with the same paths does not touch A
    install(full_name="other/thing", sha1=BASE)
    ingest_repo(db, b.id, rb.id)
    assert counts(db, a) == na and counts(db, b) == na
    assert not db.scalar(
        select(func.count()).select_from(Document).where(
            Document.org_id == b.id, Document.repository_id == ra.id
        )
    )


def test_issues_and_prs(db, setup):
    org, repo = setup
    set_fake_github_data(
        {
            "issues": {"acme/app": [{
                "number": 7, "title": "Crash on start", "body": "It crashes\nbadly",
                "state": "open", "html_url": "https://github.com/acme/app/issues/7",
                "user": {"login": "alice"}, "labels": [{"name": "bug"}, {"name": "p1"}],
                "updated_at": "2025-01-01T00:00:00Z",
            }]},
            "pulls": {"acme/app": [{
                "number": 9, "title": "Fix crash", "body": "Fixes #7", "state": "open",
                "html_url": "https://github.com/acme/app/pull/9", "user": {"login": "bob"},
                "labels": [], "updated_at": "2025-01-02T00:00:00Z",
            }]},
            "comments": {
                "acme/app#7": [{"id": 1, "user": {"login": "carol"}, "body": "same here",
                                "created_at": "2025-01-01T01:00:00Z"}],
                "acme/app#9": [{"id": 2, "user": {"login": "alice"}, "body": "LGTM"}],
            },
            "diffs": {"acme/app#9": "diff --git a/x b/x\n+fix\n"},
        }
    )
    stats = ingest_issues_prs(db, org.id, repo.id)
    assert stats["issues_seen"] == 1 and stats["prs_seen"] == 1 and stats["documents_changed"] == 2
    issue = db.scalar(
        select(Document).where(Document.org_id == org.id, Document.source_type == "issue")
    )
    assert issue.path == "issues/7" and issue.title == "Crash on start"
    assert issue.url.endswith("/issues/7") and issue.diff is None
    assert issue.meta["state"] == "open" and issue.meta["author"] == "alice"
    assert issue.meta["labels"] == ["bug", "p1"]
    assert issue.meta["comments"][0]["author"] == "carol"
    pr = db.scalar(select(Document).where(Document.org_id == org.id, Document.source_type == "pr"))
    assert pr.path == "pulls/9" and "+fix" in pr.diff
    chunks = db.scalars(select(Chunk).where(Chunk.document_id == issue.id)).all()
    kinds = {c.meta["kind"] for c in chunks}
    assert kinds == {"body", "comment"}
    assert any("same here" in c.text for c in chunks)
    assert all(c.embedding_model == "fake-hash-768" for c in chunks)

    again = ingest_issues_prs(db, org.id, repo.id)
    assert again["documents_unchanged"] == 2 and again["documents_changed"] == 0

    data = {"comments": {"acme/app#7": [{"id": 1, "user": {"login": "carol"}, "body": "edited"}]}}
    from app.services.github_app import _fake_data

    _fake_data["comments"].update(data["comments"])
    third = ingest_issues_prs(db, org.id, repo.id, numbers=[7])
    assert third["documents_changed"] == 1 and third["issues_seen"] == 1 and third["prs_seen"] == 0
    db.refresh(issue)
    assert issue.version == 2
    assert any("edited" in c.text for c in db.scalars(
        select(Chunk).where(Chunk.document_id == issue.id)))


def test_repository_row_unchanged_by_issues(db, setup):
    org, repo = setup
    set_fake_github_data({})
    ingest_issues_prs(db, org.id, repo.id)
    got = db.scalar(select(Repository).where(Repository.id == repo.id))
    assert got.index_status == "pending"


def test_ingest_stores_document_content(db, setup):
    org, repo = setup
    install(sha1=BASE)
    ingest_repo(db, org.id, repo.id, embedder=FakeEmbedder())
    doc = db.scalar(select(Document).where(Document.org_id == org.id, Document.path == "src/a.py"))
    assert doc.content == PY


class OtherEmbedder(FakeEmbedder):
    name = "other-model"


def test_switching_embedder_reembeds_unchanged_files(db, setup):
    """Same bytes + different embedding model => chunks re-embedded, version not bumped."""
    org, repo = setup
    install(sha1={"a.py": PY})
    ingest_repo(db, org.id, repo.id, kind="full", embedder=FakeEmbedder())
    doc = db.scalar(select(Document).where(Document.org_id == org.id))
    version = doc.version
    before = {c.id for c in db.scalars(select(Chunk).where(Chunk.org_id == org.id))}

    stats = ingest_repo(db, org.id, repo.id, kind="full", embedder=OtherEmbedder())
    db.expire_all()
    chunks = db.scalars(select(Chunk).where(Chunk.org_id == org.id)).all()
    assert stats["files_reembedded"] == 1
    assert {c.embedding_model for c in chunks} == {"other-model"}
    assert {c.id for c in chunks}.isdisjoint(before)
    assert db.scalar(select(Document).where(Document.org_id == org.id)).version == version

    again = ingest_repo(db, org.id, repo.id, kind="full", embedder=OtherEmbedder())
    assert again.get("files_reembedded", 0) == 0 and again["files_unchanged"] == 1


class CountingEmbedder(FakeEmbedder):
    def __init__(self):
        super().__init__()
        self.calls = []
        self.texts: list[str] = []

    def embed(self, texts, input_type="document"):
        self.calls.append(len(texts))
        self.texts.extend(texts)
        return super().embed(texts, input_type)


def test_one_embed_call_per_flush_across_many_files(db, setup):
    org, repo = setup
    files = {f"src/m{i}.py": f"def f{i}():\n    return {i}\n" for i in range(10)}
    install(sha1=files)
    emb = CountingEmbedder()
    stats = ingest_repo(db, org.id, repo.id, embedder=emb)
    assert stats["files_added"] == 10
    assert len(emb.calls) == 1 and emb.calls[0] >= 10
    again = CountingEmbedder()
    ingest_repo(db, org.id, repo.id, embedder=again)
    assert again.calls == []


def test_commit_every_flushes_in_batches(db, setup, monkeypatch):
    from app.services import ingest as ing

    monkeypatch.setattr(ing, "COMMIT_EVERY", 4)
    org, repo = setup
    install(sha1={f"src/m{i}.py": f"def f{i}():\n    return {i}\n" for i in range(10)})
    emb = CountingEmbedder()
    ingest_repo(db, org.id, repo.id, embedder=emb)
    assert len(emb.calls) == 3  # 4 + 4 + 2 files


def test_reembeds_after_migration_style_reset(db, setup):
    """0005 NULLs embedding + embedding_model; next ingest re-embeds all files, no version bump."""
    from sqlalchemy import update

    org, repo = setup
    install(sha1={"a.py": PY, "b.py": "def g():\n    return 3\n"})
    ingest_repo(db, org.id, repo.id, kind="full", embedder=FakeEmbedder())
    docs_q = select(Document).where(Document.org_id == org.id)
    versions = {d.path: d.version for d in db.scalars(docs_q)}
    db.execute(update(Chunk).where(Chunk.org_id == org.id).values(embedding=None,
                                                                  embedding_model=None))
    db.commit()
    stats = ingest_repo(db, org.id, repo.id, kind="full", embedder=FakeEmbedder())
    db.expire_all()
    assert stats["files_reembedded"] == 2
    chunks = db.scalars(select(Chunk).where(Chunk.org_id == org.id)).all()
    assert chunks and all(c.embedding is not None and c.embedding_model == "fake-hash-768"
                          for c in chunks)
    assert {d.path: d.version for d in db.scalars(docs_q)} == versions


def test_only_changed_chunks_are_embedded(db, setup):
    org, repo = setup
    install(sha1=BASE)
    emb = CountingEmbedder()
    s1 = ingest_repo(db, org.id, repo.id, embedder=emb)
    assert s1["chunks_embedded"] == 5 and s1["chunks_reused"] == 0
    assert set(s1["timings"]) == {"fetch", "parse", "embed", "db", "total"}
    new = dict(BASE, **{"src/a.py": PY + "\n\ndef gamma():\n    return 3\n"})
    install(sha1=BASE, sha2=new)
    emb.texts.clear()
    s2 = ingest_repo(db, org.id, repo.id, sha="sha2", embedder=emb)
    # a.py changed: alpha/beta/imports reused, only gamma embedded
    assert s2["chunks_embedded"] == 1 and s2["chunks_reused"] == 3
    assert len(emb.texts) == 1 and "gamma" in emb.texts[0]
    hashes = list(db.scalars(select(Chunk.content_hash).where(Chunk.org_id == org.id)))
    assert all(hashes) and len(hashes) == 6


def test_legacy_null_hash_chunks_are_reembedded_once(db, setup):
    org, repo = setup
    install(sha1=BASE)
    ingest_repo(db, org.id, repo.id)
    db.execute(Chunk.__table__.update().where(Chunk.org_id == org.id).values(content_hash=None))
    db.commit()
    new = dict(BASE, **{"README.md": "# Hi\n\nchanged\n"})
    install(sha2=new)
    emb = CountingEmbedder()
    stats = ingest_repo(db, org.id, repo.id, sha="sha2", embedder=emb)
    assert stats["chunks_embedded"] == 1  # only the changed doc is touched
    assert all(db.scalars(select(Chunk.content_hash).where(Chunk.document_id.in_(
        select(Document.id).where(Document.path == "README.md", Document.org_id == org.id)))))


def test_reuse_is_scoped_to_org(db, make_user, make_org, make_repo):
    o1, o2 = make_org(make_user()), make_org(make_user())
    r1, r2 = make_repo(o1), make_repo(o2)
    install(sha1=BASE)
    ingest_repo(db, o1.id, r1.id)
    emb = CountingEmbedder()
    stats = ingest_repo(db, o2.id, r2.id, embedder=emb)
    assert stats["chunks_reused"] == 0 and stats["chunks_embedded"] == 5
