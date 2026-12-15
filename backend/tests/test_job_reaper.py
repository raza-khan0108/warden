from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import text

from app.config import get_settings
from app.db import engine
from app.models import IngestionJob
from app.services.github_app import set_fake_github_data
from app.services.jobs import enqueue_job, reap_stuck_jobs
from app.workers import tasks
from app.workers.celery_app import celery_app
from tests.test_ingest import BASE, install

OLD = timedelta(hours=2)


@pytest.fixture
def setup(db, make_user, make_org, make_repo):
    org = make_org(make_user())
    return org, make_repo(org)


def _job(db, org, repo, status, age=OLD, kind="full"):
    ts = datetime.now(UTC) - age
    j = IngestionJob(org_id=org.id, repository_id=repo.id, kind=kind, status=status,
                     created_at=ts, started_at=ts if status == "running" else None)
    db.add(j)
    db.commit()
    return j


def _state(db, *objs):
    db.expire_all()
    return [db.get(type(o), o.id) for o in objs]


def test_stuck_running_failed_and_repo_reset(db, setup):
    org, repo = setup
    repo.index_status = "indexing"
    repo.last_indexed_sha = "abc"
    j = _job(db, org, repo, "running")
    assert reap_stuck_jobs(db, org_id=org.id) == [j.id]
    j, repo = _state(db, j, repo)
    assert j.status == "failed" and j.finished_at is not None
    assert "Re-index" in j.error and "timed out" in j.error
    assert repo.index_status == "failed"


def test_never_indexed_repo_goes_pending(db, setup):
    org, repo = setup
    repo.index_status = "indexing"
    db.commit()
    _job(db, org, repo, "running")
    reap_stuck_jobs(db, org_id=org.id)
    db.refresh(repo)
    assert repo.index_status == "pending"


def test_fresh_running_untouched(db, setup):
    org, repo = setup
    repo.index_status = "indexing"
    db.commit()
    j = _job(db, org, repo, "running", age=timedelta(seconds=30))
    assert reap_stuck_jobs(db, org_id=org.id) == []
    j, repo = _state(db, j, repo)
    assert j.status == "running" and repo.index_status == "indexing"


def test_queued_past_timeout_reaped(db, setup):
    org, repo = setup
    j = _job(db, org, repo, "queued")
    assert reap_stuck_jobs(db, org_id=org.id) == [j.id]
    assert _state(db, j)[0].status == "failed"


def test_custom_timeout_and_now(db, setup):
    org, repo = setup
    j = _job(db, org, repo, "queued", age=timedelta(seconds=100))
    assert reap_stuck_jobs(db, org_id=org.id, timeout_seconds=200) == []
    assert reap_stuck_jobs(db, org_id=org.id, timeout_seconds=200,
                           now=datetime.now(UTC) + timedelta(seconds=150)) == [j.id]


def test_finished_jobs_untouched(db, setup):
    org, repo = setup
    a, b = _job(db, org, repo, "completed"), _job(db, org, repo, "failed")
    assert reap_stuck_jobs(db, org_id=org.id) == []
    assert [x.status for x in _state(db, a, b)] == ["completed", "failed"]


def test_other_org_untouched(db, make_user, make_org, make_repo, setup):
    org, repo = setup
    org_b = make_org(make_user())
    repo_b = make_repo(org_b, "b/app")
    repo_b.index_status = "indexing"
    db.commit()
    jb = _job(db, org_b, repo_b, "running")
    _job(db, org, repo, "running")
    assert len(reap_stuck_jobs(db, org_id=org.id)) == 1
    jb, repo_b = _state(db, jb, repo_b)
    assert jb.status == "running" and repo_b.index_status == "indexing"
    assert reap_stuck_jobs(db) == [jb.id]  # all-orgs sweep (worker_ready)


def test_second_call_noop(db, setup):
    org, repo = setup
    _job(db, org, repo, "running")
    assert len(reap_stuck_jobs(db, org_id=org.id)) == 1
    assert reap_stuck_jobs(db, org_id=org.id) == []


def test_live_advisory_lock_is_respected(db, setup):
    org, repo = setup
    j = _job(db, org, repo, "running")
    conn = engine.connect().execution_options(isolation_level="AUTOCOMMIT")
    try:
        conn.execute(text("SELECT pg_advisory_lock(:k)"), {"k": tasks._lock_key(repo.id)})
        assert reap_stuck_jobs(db, org_id=org.id) == []
        conn.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": tasks._lock_key(repo.id)})
    finally:
        conn.close()
    assert reap_stuck_jobs(db, org_id=org.id) == [j.id]


def test_other_active_job_keeps_repo_indexing(db, setup):
    org, repo = setup
    repo.index_status = "indexing"
    db.commit()
    _job(db, org, repo, "running")
    fresh = _job(db, org, repo, "queued", age=timedelta(seconds=5))
    assert len(reap_stuck_jobs(db, org_id=org.id)) == 1
    repo, fresh = _state(db, repo, fresh)
    assert repo.index_status == "indexing" and fresh.status == "queued"


def test_reaped_repo_can_be_reenqueued_and_runs(db, setup):
    org, repo = setup
    repo.index_status = "indexing"
    db.commit()
    old = _job(db, org, repo, "running")
    install(sha1=BASE)
    prev = celery_app.conf.task_always_eager
    celery_app.conf.task_always_eager = True
    try:
        new = enqueue_job(db, org.id, repo.id, "full")  # reaps first, then runs eagerly
    finally:
        celery_app.conf.task_always_eager = prev
    old, new, repo = _state(db, old, new, repo)
    assert old.status == "failed"
    assert new.status == "completed" and repo.index_status == "ready"


def test_lazy_hook_on_list_endpoints_and_reindex(db, setup, client_for, make_user, delays):
    org, repo = setup
    from app.models import Membership

    owner = db.query(Membership).filter_by(org_id=org.id).one().user_id
    from app.models import User

    c = client_for(db.get(User, owner))
    repo.index_status = "indexing"
    db.commit()
    j = _job(db, org, repo, "running")
    r = c.get(f"/orgs/{org.id}/repos").json()
    assert r[0]["index_status"] == "pending" and r[0]["last_job"]["status"] == "failed"
    j = _state(db, j)[0]
    assert j.status == "failed"
    # jobs list and re-index path
    j2 = _job(db, org, repo, "queued")
    assert c.get(f"/orgs/{org.id}/jobs").json()[0]["status"] == "failed"
    j3 = _job(db, org, repo, "running")
    set_fake_github_data({"repos": [{"id": repo.github_repo_id, "full_name": "acme/app"}]})
    resp = c.post(f"/orgs/{org.id}/repos/{repo.id}/ingest", json={"kind": "full"})
    assert resp.status_code == 202
    assert [x.status for x in _state(db, j2, j3)] == ["failed", "failed"]
    assert get_settings().job_stuck_seconds == 1800
