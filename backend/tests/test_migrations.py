"""Requires Postgres (pgvector image)."""
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import inspect, text

from alembic import command
from app.db import engine
from app.models import Base
from tests.conftest import alembic_config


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
        assert not tables & {"users", "organizations", "memberships", "integrations"}
        assert not {"vector", "pg_trgm"} & _extensions()
    finally:
        command.upgrade(cfg, "head")
    tables = set(inspect(engine).get_table_names())
    assert {"users", "organizations", "memberships", "integrations"} <= tables
    assert {"vector", "pg_trgm"} <= _extensions()


def test_no_model_migration_drift(migrated):
    with engine.connect() as conn:
        ctx = MigrationContext.configure(conn)
        diff = compare_metadata(ctx, Base.metadata)
    assert diff == []
