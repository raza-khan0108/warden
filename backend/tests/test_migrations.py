"""Requires Postgres (pgvector image)."""
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import inspect, text

from alembic import command
from app.db import engine
from app.models import Base
from tests.conftest import alembic_config

CORE = {"users", "organizations", "memberships", "integrations"}
CONTENT = {"repositories", "documents", "chunks", "ingestion_jobs"}
WEEK3 = {"conversations", "messages", "blame_cache", "symbol_graph", "agent_runs"}


def _extensions():
    with engine.connect() as c:
        return {r[0] for r in c.execute(text("SELECT extname FROM pg_extension"))}


def test_extensions_exist(migrated):
    assert {"vector", "pg_trgm"} <= _extensions()


def test_upgrade_downgrade_upgrade(migrated):
    cfg = alembic_config()
    try:
        command.downgrade(cfg, "base")
        tables = set(inspect(engine).get_table_names())
        assert not tables & (CORE | CONTENT | WEEK3)
        assert not {"vector", "pg_trgm"} & _extensions()
    finally:
        command.upgrade(cfg, "head")
    tables = set(inspect(engine).get_table_names())
    assert CORE | CONTENT | WEEK3 <= tables
    assert {"vector", "pg_trgm"} <= _extensions()


def test_no_model_migration_drift(migrated):
    with engine.connect() as conn:
        ctx = MigrationContext.configure(conn)
        diff = compare_metadata(ctx, Base.metadata)
    assert diff == []


def _col_type():
    with engine.connect() as c:
        return c.execute(text(
            "SELECT format_type(atttypid, atttypmod) FROM pg_attribute "
            "WHERE attrelid='chunks'::regclass AND attname='embedding'")).scalar()


def _hnsw_exists():
    with engine.connect() as c:
        return c.execute(text(
            "SELECT count(*) FROM pg_indexes WHERE indexname='ix_chunks_embedding_hnsw'")
        ).scalar() == 1


def test_0005_resize_up_down_up_nulls_embeddings(migrated):
    import uuid

    cfg = alembic_config()
    org, repo, doc = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    try:
        command.downgrade(cfg, "0004")
        assert _col_type() == "vector(1024)"
        vec = "[" + ",".join(["0.1"] * 1024) + "]"
        with engine.begin() as c:
            c.execute(text("TRUNCATE chunks, documents, repositories, organizations CASCADE"))
            c.execute(text("INSERT INTO organizations (id, name, slug) "
                           "VALUES (:i, 'o', 'o-mig')"), {"i": org})
            c.execute(text("INSERT INTO repositories (id, org_id, github_repo_id, full_name, "
                           "default_branch) VALUES (:r, :o, 1, 'a/b', 'main')"),
                      {"r": repo, "o": org})
            c.execute(text("INSERT INTO documents (id, org_id, repository_id, source_type, path, "
                           "content_hash) VALUES (:d, :o, :r, 'code', 'a.py', 'h')"),
                      {"d": doc, "o": org, "r": repo})
            c.execute(text("INSERT INTO chunks (id, org_id, document_id, text, start_line, "
                           "end_line, embedding, embedding_model) VALUES (:i, :o, :d, 't', 1, 2, "
                           "CAST(:v AS vector), 'm')"),
                      {"i": uuid.uuid4(), "o": org, "d": doc, "v": vec})
        command.upgrade(cfg, "0005")
        assert _col_type() == "vector(768)" and _hnsw_exists()
        with engine.connect() as c:
            row = c.execute(text("SELECT embedding IS NULL, embedding_model IS NULL, count(*) "
                                 "OVER () FROM chunks")).one()
        assert row == (True, True, 1)
        command.downgrade(cfg, "0004")
        assert _col_type() == "vector(1024)" and _hnsw_exists()
    finally:
        command.upgrade(cfg, "head")
    assert _col_type() == "vector(768)" and _hnsw_exists()
