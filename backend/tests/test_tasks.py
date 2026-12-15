import uuid

import pytest
from sqlalchemy import select, text

from app.config import get_settings
from app.db import SessionLocal, engine
from app.models import Chunk, IngestionJob
from app.services import jobs as jobs_mod
from app.services.github_app import set_fake_github_data
from app.services.jobs import enqueue_job
from app.workers import tasks
from app.workers.celery_app import celery_app
from tests.test_ingest import BASE, install


@pytest.fixture
def setup(db, make_user, make_org, make_repo):
    org = make_org(make_user())
    return org, make_repo(org)


def _job(db, org, repo, kind="full", payload=None):
    j = IngestionJob(org_id=org.id, repository_id=repo.id, kind=kind, payload=payload or {})
    db.add(j)
    db.commit()
    return j


def _reload(db, job):
    db.expire_all()
    return db.get(IngestionJob, job.id)


def test_celery_includes_tasks_module():
    assert "app.workers.tasks" in celery_app.conf.include
    assert "warden.run_ingestion_job" in celery_app.tasks or tasks.run_ingestion_job


def test_success_transitions(db, setup):
    org, repo = setup
    install(sha1=BASE)
    job = _job(db, org, repo)
    out = tasks.process_job(job.id, org.id)
    assert out.status == "done"
    j = _reload(db, job)
    assert j.status == "completed" and j.attempts == 1 and j.error is None
    assert j.started_at and j.finished_at
    assert j.payload["stats"]["files_changed"] == 3
    db.refresh(repo)
    assert repo.index_status == "ready"


def test_task_function_direct_call(db, setup):
    org, repo = setup
    install(sha1=BASE)
    job = _job(db, org, repo)
    res = tasks.run_ingestion_job.run(str(job.id), str(org.id))
    assert res == {"status": "done"}


def test_incremental_and_issues_dispatch(db, setup):
    org, repo = setup
    install(sha1=BASE)
    tasks.process_job(_job(db, org, repo).id, org.id)
    new = dict(BASE, **{"src/a.py": "def only():\n    pass\n"})
    install(sha2=new)
    j = _job(db, org, repo, "incremental", {"sha": "sha2", "paths": ["src/a.py"], "removed": []})
    assert tasks.process_job(j.id, org.id).status == "done"
    assert _reload(db, j).payload["stats"]["files_changed"] == 1
    set_fake_github_data({})
    j2 = _job(db, org, repo, "issues", {})
    assert tasks.process_job(j2.id, org.id).status == "done"
    assert "issues_seen" in _reload(db, j2).payload["stats"]


def test_error_retry_then_final_failure(db, setup, monkeypatch):
    org, repo = setup
    monkeypatch.setattr(get_settings(), "ingest_max_retries", 2)

    def boom(*a, **k):
        raise RuntimeError("kaboom token ghs_abcdefghijklmnop1234")

    monkeypatch.setattr(tasks, "ingest_repo", boom)
    job = _job(db, org, repo)
    o1 = tasks.process_job(job.id, org.id)
    assert o1.status == "retry" and o1.countdown >= 5
    j = _reload(db, job)
    assert j.status == "queued" and j.attempts == 1
    assert "kaboom" in j.error and "ghs_abcdefghijklmnop1234" not in j.error
    o2 = tasks.process_job(job.id, org.id)
    assert o2.status == "retry" and o2.countdown >= 10  # exponential
    o3 = tasks.process_job(job.id, org.id)
    assert o3.status == "failed"
    j = _reload(db, job)
    assert j.status == "failed" and j.attempts == 3 and j.finished_at
    db.refresh(repo)
    assert repo.index_status == "failed"
    assert tasks.process_job(job.id, org.id).status == "skipped"  # terminal jobs don't rerun


def test_permanent_error_fails_immediately(db, setup):
    org, repo = setup
    set_fake_github_data({"branches": {"acme/app": {"main": "nope"}}})
    job = _job(db, org, repo)
    assert tasks.process_job(job.id, org.id).status == "failed"  # tarball 404 -> permanent
    j = _reload(db, job)
    assert j.status == "failed" and j.attempts == 1 and "404" in j.error


def test_backoff_grows_and_has_jitter():
    vals = [tasks.backoff_seconds(n) for n in (1, 2, 3, 4)]
    assert [round(v // 5) for v in vals][0] == 1
    assert vals[1] >= 10 and vals[2] >= 20 and vals[3] >= 40
    assert tasks.backoff_seconds(50) <= 750


def test_celery_retry_is_requested(db, setup, monkeypatch):
    org, repo = setup
    monkeypatch.setattr(tasks, "ingest_repo", lambda *a, **k: (_ for _ in ()).throw(OSError("x")))
    job = _job(db, org, repo)
    from celery.exceptions import Retry

    with pytest.raises(Retry):
        tasks.run_ingestion_job.run(str(job.id), str(org.id))


def test_busy_repository_defers(db, setup):
    org, repo = setup
    install(sha1=BASE)
    job = _job(db, org, repo)
    holder = engine.connect().execution_options(isolation_level="AUTOCOMMIT")
    key = tasks._lock_key(repo.id)
    holder.execute(text("SELECT pg_advisory_lock(:k)"), {"k": key})
    try:
        out = tasks.process_job(job.id, org.id)
        assert out.status == "busy" and out.countdown > 0
        j = _reload(db, job)
        assert j.status == "queued" and j.attempts == 0
        from celery.exceptions import Retry

        with pytest.raises(Retry):
            tasks.run_ingestion_job.run(str(job.id), str(org.id))
    finally:
        holder.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": key})
        holder.close()
    assert tasks.process_job(job.id, org.id).status == "done"  # lock released after use
    assert tasks.process_job(_job(db, org, repo).id, org.id).status == "done"


def test_job_scoped_by_org(db, make_user, make_org, make_repo):
    a, b = make_org(make_user()), make_org(make_user())
    ra = make_repo(a)
    install(sha1=BASE)
    job = _job(db, a, ra)
    assert tasks.process_job(job.id, b.id).status == "missing"
    assert _reload(db, job).status == "queued"
    with SessionLocal() as s:
        assert s.scalar(select(Chunk.id).where(Chunk.org_id == b.id)) is None


def test_enqueue_job_calls_delay_after_commit(db, setup, monkeypatch):
    org, repo = setup
    seen = []

    def fake_delay(job_id, org_id):
        with SessionLocal() as s:  # a different session must already see the committed row
            seen.append(s.get(IngestionJob, uuid.UUID(job_id)) is not None)

    monkeypatch.setattr(tasks.run_ingestion_job, "delay", fake_delay)
    job = enqueue_job(db, org.id, repo.id, "full", {"sha": "sha1"})
    assert job.status == "queued" and job.org_id == org.id and job.payload == {"sha": "sha1"}
    assert seen == [True]
    with pytest.raises(ValueError):
        enqueue_job(db, org.id, repo.id, "bogus")
    with pytest.raises(LookupError):
        enqueue_job(db, uuid.uuid4(), repo.id, "full")
    assert jobs_mod.enqueue_job is enqueue_job
