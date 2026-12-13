import os

# Must be set before app modules import (settings are cached, engine built at import).
os.environ["ENV"] = "test"
os.environ.setdefault(
    "DATABASE_URL", "postgresql+psycopg://warden:warden@localhost:5432/warden"
)
os.environ["SECRET_KEY"] = "test-secret"
os.environ["GITHUB_WEBHOOK_SECRET"] = "whsec-test"
os.environ["GITHUB_APP_SLUG"] = "warden-test"
os.environ["FRONTEND_URL"] = "http://frontend.test"

import uuid  # noqa: E402
from pathlib import Path  # noqa: E402

import pytest  # noqa: E402
from alembic.config import Config  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import text  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402

from alembic import command  # noqa: E402
from app.config import get_settings  # noqa: E402
from app.db import SessionLocal, engine, get_db  # noqa: E402
from app.main import app  # noqa: E402
from app.models import Membership, Organization, Role, User  # noqa: E402
from app.services.sessions import COOKIE_NAME, create_session_token  # noqa: E402

BACKEND_DIR = Path(__file__).resolve().parent.parent
TABLES = (
    "llm_cache, org_token_usage, messages, conversations, agent_runs, symbol_graph, blame_cache, "
    "ingestion_jobs, chunks, documents, repositories, "
    "integrations, memberships, organizations, users"
)


def alembic_config() -> Config:
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    return cfg


@pytest.fixture(scope="session")
def migrated():
    """Run `alembic upgrade head` once per session (requires Postgres)."""
    command.upgrade(alembic_config(), "head")
    yield


@pytest.fixture
def db(migrated) -> Session:
    """A session on a freshly truncated database."""
    with engine.begin() as conn:
        conn.execute(text(f"TRUNCATE {TABLES} RESTART IDENTITY CASCADE"))
    session = SessionLocal()
    try:
        yield session
    finally:
        session.close()


@pytest.fixture
def settings():
    return get_settings()


def _new_client() -> TestClient:
    return TestClient(app, follow_redirects=False)


@pytest.fixture
def client() -> TestClient:
    """Anonymous client. Does not touch the DB unless the request does."""
    app.dependency_overrides[get_db] = _override_get_db
    c = _new_client()
    yield c
    app.dependency_overrides.clear()


def _override_get_db():
    s = SessionLocal()
    try:
        yield s
    finally:
        s.close()


@pytest.fixture
def make_user(db):
    counter = iter(range(1000, 100000))

    def _make(login: str | None = None) -> User:
        gid = next(counter)
        u = User(github_id=gid, login=login or f"user{gid}", email=f"u{gid}@example.com")
        db.add(u)
        db.commit()
        return u

    return _make


@pytest.fixture
def client_for(db):
    """Build an authenticated client for a user (separate cookie jar per call)."""
    app.dependency_overrides[get_db] = _override_get_db

    def _client(user: User) -> TestClient:
        c = _new_client()
        c.cookies.set(COOKIE_NAME, create_session_token(user.id))
        return c

    yield _client
    app.dependency_overrides.clear()


@pytest.fixture
def make_org(db):
    def _make(owner: User, slug: str | None = None, name: str = "Org") -> Organization:
        org = Organization(name=name, slug=slug or f"org-{uuid.uuid4().hex[:8]}")
        db.add(org)
        db.flush()
        db.add(Membership(user_id=owner.id, org_id=org.id, role=Role.owner))
        db.commit()
        return org

    return _make


@pytest.fixture
def add_member(db):
    def _add(org: Organization, user: User, role: Role = Role.member) -> Membership:
        m = Membership(user_id=user.id, org_id=org.id, role=role)
        db.add(m)
        db.commit()
        return m

    return _add


@pytest.fixture(autouse=True)
def _reset_fake_github():
    from app.services.github_app import set_fake_github_data

    set_fake_github_data(None)
    yield
    set_fake_github_data(None)


@pytest.fixture
def make_repo(db):
    """Create (org-scoped) Repository + github Integration. Returns the Repository."""
    from app.models import Integration, Repository

    counter = iter(range(1, 100000))

    def _make(org: Organization, full_name: str = "acme/app", default_branch: str = "main"):
        n = next(counter)
        if not db.scalar(
            __import__("sqlalchemy").select(Integration.id).where(Integration.org_id == org.id)
        ):
            db.add(
                Integration(org_id=org.id, type="github", installation_id=9000 + n * 7 + 1)
            )
        repo = Repository(
            org_id=org.id, github_repo_id=n, full_name=full_name, default_branch=default_branch
        )
        db.add(repo)
        db.commit()
        return repo

    return _make


@pytest.fixture
def delays(monkeypatch):
    """Capture Celery `.delay` calls (no broker needed): list of (job_id, org_id)."""
    from app.workers import tasks

    calls: list[tuple[str, str]] = []
    monkeypatch.setattr(
        tasks.run_ingestion_job, "delay", lambda job_id, org_id: calls.append((job_id, org_id))
    )
    return calls
