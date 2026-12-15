"""least-privilege runtime DB role; audit triggers fire even under session_replication_role=replica

The role name/password come from WARDEN_APP_DB_USER (default warden_app) and
WARDEN_APP_DB_PASSWORD at migration time. With no password nothing is created or granted, so
`alembic upgrade head` still works everywhere. An existing role keeps its password.

Revision ID: 0012
Revises: 0011
"""
import logging

from sqlalchemy import text

from alembic import op
from app.config import get_settings

revision = "0012"
down_revision = "0011"
branch_labels = None
depends_on = None

log = logging.getLogger("alembic.runtime.migration")


def _role() -> tuple[str, str]:
    s = get_settings()
    return (s.app_db_user or "warden_app"), s.app_db_password


def _fmt(conn, template: str, *args: str) -> str:
    """Server-side format() so identifiers/literals are quoted by Postgres itself."""
    binds = "".join(f", CAST(:a{i} AS text)" for i in range(len(args)))
    params = {f"a{i}": v for i, v in enumerate(args)}
    return conn.execute(
        text(f"SELECT format(CAST(:t AS text){binds})"), {"t": template, **params}
    ).scalar_one()


def upgrade() -> None:
    conn = op.get_bind()
    op.execute("ALTER TABLE audit_logs ENABLE ALWAYS TRIGGER audit_logs_no_update_delete")
    op.execute("ALTER TABLE audit_logs ENABLE ALWAYS TRIGGER audit_logs_no_truncate")

    user, password = _role()
    if not password:
        log.warning("WARDEN_APP_DB_PASSWORD is not set: skipping runtime role creation and grants")
        return
    exists = conn.execute(
        text("SELECT 1 FROM pg_roles WHERE rolname = :u"), {"u": user}
    ).scalar()
    if not exists:
        conn.execute(text(_fmt(
            conn,
            "CREATE ROLE %I LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT PASSWORD %L",
            user, password,
        )))
    stmts = [
        "GRANT CONNECT ON DATABASE %I TO %I",
        "GRANT USAGE ON SCHEMA public TO %I",
        "GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO %I",
        "GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO %I",
        "REVOKE ALL ON audit_logs FROM %I",
        "GRANT SELECT, INSERT ON audit_logs TO %I",
        "REVOKE ALL ON alembic_version FROM %I",
        "ALTER DEFAULT PRIVILEGES IN SCHEMA public "
        "GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO %I",
        "ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT USAGE, SELECT ON SEQUENCES TO %I",
    ]
    db = conn.execute(text("SELECT current_database()")).scalar_one()
    for st in stmts:
        args = (db, user) if "DATABASE" in st else (user,)
        conn.execute(text(_fmt(conn, st, *args)))


def downgrade() -> None:
    conn = op.get_bind()
    user, _ = _role()
    if conn.execute(text("SELECT 1 FROM pg_roles WHERE rolname = :u"), {"u": user}).scalar():
        db = conn.execute(text("SELECT current_database()")).scalar_one()
        stmts = [
            "ALTER DEFAULT PRIVILEGES IN SCHEMA public "
            "REVOKE SELECT, INSERT, UPDATE, DELETE ON TABLES FROM %I",
            "ALTER DEFAULT PRIVILEGES IN SCHEMA public REVOKE USAGE, SELECT ON SEQUENCES FROM %I",
            "REVOKE ALL ON ALL TABLES IN SCHEMA public FROM %I",
            "REVOKE ALL ON ALL SEQUENCES IN SCHEMA public FROM %I",
            "REVOKE USAGE ON SCHEMA public FROM %I",
            "REVOKE CONNECT ON DATABASE %I FROM %I",
        ]
        for st in stmts:
            args = (db, user) if "DATABASE" in st else (user,)
            conn.execute(text(_fmt(conn, st, *args)))
    op.execute("ALTER TABLE audit_logs ENABLE TRIGGER audit_logs_no_update_delete")
    op.execute("ALTER TABLE audit_logs ENABLE TRIGGER audit_logs_no_truncate")
