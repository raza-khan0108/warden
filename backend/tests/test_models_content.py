"""Requires Postgres (pgvector image)."""
import pytest
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from alembic import command
from app.db import engine
from app.models import Chunk, Document, IngestionJob, Organization, Repository
from tests.conftest import alembic_config


def _org(db: Session, slug: str) -> Organization:
    org = Organization(name=slug, slug=slug)
    db.add(org)
    db.flush()
    return org


def _repo(db: Session, org: Organization, gh_id: int = 1) -> Repository:
    r = Repository(
        org_id=org.id, github_repo_id=gh_id, full_name=f"o/r{gh_id}", default_branch="main"
    )
    db.add(r)
    db.flush()
    return r


def _doc(db: Session, repo: Repository, path: str = "a.py", source_type: str = "code") -> Document:
    d = Document(
        org_id=repo.org_id,
        repository_id=repo.id,
        source_type=source_type,
        path=path,
        content_hash="h",
    )
    db.add(d)
    db.flush()
    return d


def test_defaults(db):
    org = _org(db, "a")
    repo = _repo(db, org)
    doc = _doc(db, repo)
    job = IngestionJob(org_id=org.id, repository_id=repo.id, kind="full")
    db.add(job)
    db.commit()
    assert repo.index_status == "pending" and repo.updated_at is not None
    assert doc.version == 1 and doc.meta == {}
    assert job.status == "queued" and job.attempts == 0 and job.payload == {}


def test_org_scoped_repo_uniqueness(db):
    a, b = _org(db, "a"), _org(db, "b")
    _repo(db, a, 42)
    _repo(db, b, 42)  # same GitHub repo in a different org is allowed
    db.commit()
    db.add(Repository(org_id=a.id, github_repo_id=42, full_name="x/y", default_branch="main"))
    with pytest.raises(IntegrityError):
        db.commit()
    db.rollback()


def test_document_uniqueness_per_repo(db):
    org = _org(db, "a")
    repo = _repo(db, org)
    _doc(db, repo, "issues/1", "issue")
    _doc(db, repo, "issues/1", "pr")  # different source_type ok
    db.commit()
    with pytest.raises(IntegrityError):
        _doc(db, repo, "issues/1", "issue")
    db.rollback()


def test_cascade_delete_from_org(db):
    a, b = _org(db, "a"), _org(db, "b")
    for org in (a, b):
        repo = _repo(db, org)
        doc = _doc(db, repo)
        db.add(Chunk(org_id=org.id, document_id=doc.id, text="x", start_line=1, end_line=2))
        db.add(IngestionJob(org_id=org.id, repository_id=repo.id, kind="full"))
    db.commit()
    db.delete(a)
    db.commit()
    for model in (Repository, Document, Chunk, IngestionJob):
        rows = db.scalars(select(model)).all()
        assert len(rows) == 1 and rows[0].org_id == b.id, model


def test_generated_tsv_populated(db):
    org = _org(db, "a")
    doc = _doc(db, _repo(db, org))
    c = Chunk(
        org_id=org.id,
        document_id=doc.id,
        symbol="parse_config",
        text="def parse_config(path): return load(path)",
        start_line=1,
        end_line=1,
    )
    db.add(c)
    db.commit()
    db.refresh(c)
    assert c.tsv is not None and "'parse'" in c.tsv
    hit = db.scalar(
        select(func.count())
        .select_from(Chunk)
        .where(Chunk.org_id == org.id, Chunk.tsv.op("@@")(func.plainto_tsquery("simple", "load")))
    )
    assert hit == 1


def test_vector_roundtrip(db):
    org = _org(db, "a")
    doc = _doc(db, _repo(db, org))
    vec = [float(i % 7) / 7 for i in range(768)]
    c = Chunk(
        org_id=org.id,
        document_id=doc.id,
        text="x",
        start_line=1,
        end_line=1,
        embedding=vec,
        embedding_model="m",
    )
    db.add(c)
    db.commit()
    db.expire_all()
    got = db.get(Chunk, c.id)
    assert len(got.embedding) == 768
    assert list(got.embedding) == pytest.approx(vec, abs=1e-5)
    near = db.scalar(
        select(Chunk.id)
        .where(Chunk.org_id == org.id)
        .order_by(Chunk.embedding.cosine_distance(vec))
        .limit(1)
    )
    assert near == c.id


def test_downgrade_upgrade_cycle(migrated):
    cfg = alembic_config()
    try:
        command.downgrade(cfg, "0002")
        with engine.connect() as c:
            names = {
                r[0]
                for r in c.execute(
                    text("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
                )
            }
        assert not names & {"repositories", "documents", "chunks", "ingestion_jobs"}
        assert "integrations" in names
    finally:
        command.upgrade(cfg, "head")
    with engine.connect() as c:
        assert c.scalar(text("SELECT to_regclass('public.chunks')")) is not None
