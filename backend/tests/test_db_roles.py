"""The runtime role (warden_app_test here) is least-privilege and cannot tamper with audit_logs."""
import uuid

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError

from alembic import command
from app.db import engine
from tests.conftest import alembic_config

USER = "warden_app_test"
PASSWORD = "test-only-app-password"


@pytest.fixture(scope="module")
def app_engine(migrated):
    url = make_url(str(engine.url)).set(username=USER, password=PASSWORD)
    eng = create_engine(url)
    yield eng
    eng.dispose()


def _fails(eng, sql: str, params=None):
    with pytest.raises(DBAPIError), eng.begin() as c:
        c.execute(text(sql), params or {})


def _audit_row(eng) -> uuid.UUID:
    rid = uuid.uuid4()
    with eng.begin() as c:
        c.execute(text(
            "INSERT INTO audit_logs (id, org_id, actor, action) "
            "VALUES (:i, :o, 'system', 'test.role')"), {"i": rid, "o": uuid.uuid4()})
    return rid


def test_role_is_unprivileged(app_engine):
    with app_engine.connect() as c:
        row = c.execute(text(
            "SELECT rolsuper, rolcreatedb, rolcreaterole, rolinherit FROM pg_roles "
            "WHERE rolname = current_user")).one()
    assert row == (False, False, False, False)


def test_audit_logs_select_insert_only(app_engine):
    rid = _audit_row(app_engine)
    with app_engine.connect() as c:
        n = c.execute(text("SELECT count(*) FROM audit_logs WHERE id=:i"), {"i": rid}).scalar()
    assert n == 1
    _fails(app_engine, "UPDATE audit_logs SET action='x' WHERE id=:i", {"i": rid})
    _fails(app_engine, "DELETE FROM audit_logs WHERE id=:i", {"i": rid})
    _fails(app_engine, "TRUNCATE audit_logs")


def test_privileges_on_audit_logs_are_exact(migrated):
    with engine.connect() as c:
        privs = {
            p for p in ("SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE", "REFERENCES", "TRIGGER")
            if c.execute(text("SELECT has_table_privilege(:u, 'audit_logs', :p)"),
                         {"u": USER, "p": p}).scalar()
        }
    assert privs == {"SELECT", "INSERT"}


def test_cannot_tamper_with_triggers(app_engine):
    rid = _audit_row(app_engine)
    _fails(app_engine, "DROP TRIGGER audit_logs_no_update_delete ON audit_logs")
    _fails(app_engine, "ALTER TABLE audit_logs DISABLE TRIGGER audit_logs_no_update_delete")
    _fails(app_engine, "ALTER TABLE audit_logs DISABLE TRIGGER ALL")
    _fails(app_engine, "DROP FUNCTION audit_logs_append_only() CASCADE")
    # session_replication_role needs superuser; even if it did not, the triggers are ALWAYS.
    _fails(app_engine, "SET session_replication_role = replica")
    _fails(app_engine, "UPDATE audit_logs SET action='x' WHERE id=:i", {"i": rid})


def test_triggers_enabled_always(migrated):
    with engine.connect() as c:
        modes = dict(c.execute(text(
            "SELECT tgname, tgenabled FROM pg_trigger WHERE tgrelid='audit_logs'::regclass "
            "AND NOT tgisinternal")).all())
    assert modes == {"audit_logs_no_update_delete": "A", "audit_logs_no_truncate": "A"}


def test_owner_replica_mode_does_not_bypass_audit_triggers(migrated):
    rid = _audit_row(engine)
    with pytest.raises(DBAPIError), engine.begin() as c:
        c.execute(text("SET LOCAL session_replication_role = replica"))
        c.execute(text("UPDATE audit_logs SET action='x' WHERE id=:i"), {"i": rid})


def test_no_ddl_and_no_catalog_secrets(app_engine):
    _fails(app_engine, "CREATE TABLE evil (id int)")
    _fails(app_engine, "ALTER TABLE repositories ADD COLUMN evil int")
    _fails(app_engine, "DROP TABLE repositories")
    _fails(app_engine, "SELECT rolpassword FROM pg_authid")
    _fails(app_engine, "CREATE ROLE evil")
    _fails(app_engine, "TRUNCATE repositories")


def test_normal_crud_on_app_tables(app_engine):
    oid = uuid.uuid4()
    slug = f"roles-{oid.hex[:8]}"
    with app_engine.begin() as c:
        c.execute(text("INSERT INTO organizations (id, name, slug) VALUES (:i, 'r', :s)"),
                  {"i": oid, "s": slug})
        c.execute(text("UPDATE organizations SET name='r2' WHERE id=:i"), {"i": oid})
        assert c.execute(text("SELECT name FROM organizations WHERE id=:i"),
                         {"i": oid}).scalar() == "r2"
        c.execute(text("DELETE FROM organizations WHERE id=:i"), {"i": oid})


def test_future_tables_inherit_default_grants(migrated, app_engine):
    try:
        with engine.begin() as c:
            c.execute(text("CREATE TABLE zz_future_probe (id int primary key)"))
        with app_engine.begin() as c:
            c.execute(text("INSERT INTO zz_future_probe VALUES (1)"))
            c.execute(text("UPDATE zz_future_probe SET id=2"))
            c.execute(text("DELETE FROM zz_future_probe"))
        _fails(app_engine, "TRUNCATE zz_future_probe")
    finally:
        with engine.begin() as c:
            c.execute(text("DROP TABLE IF EXISTS zz_future_probe"))


def test_migration_0012_downgrade_upgrade_keeps_audit_restricted(migrated):
    cfg = alembic_config()
    try:
        command.downgrade(cfg, "0011")
        with engine.connect() as c:
            assert not c.execute(
                text("SELECT has_table_privilege(:u, 'repositories', 'SELECT')"), {"u": USER}
            ).scalar()
    finally:
        command.upgrade(cfg, "head")
    with engine.connect() as c:
        assert c.execute(
            text("SELECT has_table_privilege(:u, 'audit_logs', 'UPDATE')"), {"u": USER}
        ).scalar() is False
