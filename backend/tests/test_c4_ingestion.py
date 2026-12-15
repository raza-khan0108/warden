"""C4: privacy refresh on every re-index path, streamed tarball, atomic webhook dedupe."""
import hashlib
import hmac
import io
import json
import threading
import tracemalloc

import httpx
import pytest
from sqlalchemy import func, select

from app.db import SessionLocal
from app.models import IngestionJob, Repository
from app.services import github_app, webhook_events
from app.services.github_app import GitHubError, HttpGitHubClient, set_fake_github_data
from app.services.ingest import ingest_issues_prs, ingest_repo
from tests.test_ingest import make_tar

SECRET = "whsec-test"


def _data(repo, private, tar_sha="sha1"):
    return {
        "repos": [{"id": repo.github_repo_id, "full_name": repo.full_name, "private": private}],
        "branches": {repo.full_name: {"main": tar_sha}},
        "tarballs": {f"{repo.full_name}@{tar_sha}": make_tar({"a.py": "def f():\n    return 1\n"})},
    }


@pytest.fixture
def setup(db, make_user, make_org, make_repo):
    org = make_org(make_user())
    return org, make_repo(org)


def _flags(db, repo):
    db.expire_all()
    r = db.get(Repository, repo.id)
    return r.github_private, r.is_private


# ---- (a) privacy refresh on every path ----

def test_full_refresh_sets_private_and_forces_is_private(db, setup):
    org, repo = setup
    set_fake_github_data(_data(repo, True))
    ingest_repo(db, org.id, repo.id, kind="full")
    assert _flags(db, repo) == (True, True)


def test_incremental_refresh_and_public_never_flips_is_private(db, setup):
    org, repo = setup
    set_fake_github_data(_data(repo, True))
    ingest_repo(db, org.id, repo.id, kind="full")
    # Repo is made public on GitHub: github_private follows, is_private stays (fail closed).
    set_fake_github_data(_data(repo, False))
    ingest_repo(db, org.id, repo.id, kind="incremental", paths=["a.py"], sha="sha1")
    assert _flags(db, repo) == (False, True)
    # ... and turning private again is picked up by an incremental run too.
    db.execute(Repository.__table__.update().where(Repository.id == repo.id)
               .values(github_private=False, is_private=False))
    db.commit()
    set_fake_github_data(_data(repo, True))
    ingest_repo(db, org.id, repo.id, kind="incremental", paths=["a.py"], sha="sha1")
    assert _flags(db, repo) == (True, True)


def test_issues_path_refreshes(db, setup):
    org, repo = setup
    set_fake_github_data(_data(repo, True))
    ingest_issues_prs(db, org.id, repo.id)
    assert _flags(db, repo) == (True, True)


def test_webhook_triggered_job_refreshes(db, setup, client, delays):
    from app.workers.tasks import process_job

    org, repo = setup
    set_fake_github_data(_data(repo, True))
    body = json.dumps({
        "ref": "refs/heads/main", "before": "b" * 40, "after": "sha1",
        "commits": [{"added": ["a.py"]}], "repository": {"id": repo.github_repo_id},
    }).encode()
    sig = "sha256=" + hmac.new(SECRET.encode(), body, hashlib.sha256).hexdigest()
    r = client.post("/webhooks/github", content=body, headers={
        "X-GitHub-Event": "push", "X-Hub-Signature-256": sig, "X-GitHub-Delivery": "d-1"})
    assert r.json() == {"status": "handled"}
    db = SessionLocal()
    try:
        job = db.scalar(select(IngestionJob))
        assert job.dedupe_key == "d-1"
        assert process_job(job.id, org.id).status == "done"
    finally:
        db.close()
    probe = SessionLocal()
    try:
        assert _flags(probe, repo) == (True, True)
    finally:
        probe.close()


def test_refresh_failure_does_not_block_indexing(db, setup, monkeypatch):
    org, repo = setup
    set_fake_github_data(_data(repo, False))
    monkeypatch.setattr(github_app.FakeGitHubClient, "list_installation_repos",
                        lambda self: (_ for _ in ()).throw(GitHubError("GET", "/x", 500, "boom")))
    stats = ingest_repo(db, org.id, repo.id, kind="full")
    assert stats["files_added"] == 1
    assert _flags(db, repo) == (True, True)  # unchanged: default is private (fail closed)


# ---- (b) streaming tarball ----

def _mock_client(handler):
    c = HttpGitHubClient(1, transport=httpx.MockTransport(handler), token="ghs_scoped")
    return c


def test_stream_to_file_keeps_auth_and_redirect_behaviour(monkeypatch):
    seen = []
    payload = b"x" * 600_000

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        if req.url.host == "api.github.com":
            return httpx.Response(302, headers={"location": "https://codeload.github.com/t/abc"})
        return httpx.Response(200, content=payload)

    c = _mock_client(handler)
    buf = io.BytesIO()
    assert c.download_tarball_to("o/r", "abc", buf) == len(payload)
    assert buf.getvalue() == payload
    assert seen[0].headers["authorization"] == "token ghs_scoped"
    assert "authorization" not in seen[1].headers  # dropped cross-origin


def test_stream_error_status_raises_github_error():
    c = _mock_client(lambda r: httpx.Response(404, json={"message": "Not Found"}))
    with pytest.raises(GitHubError) as e:
        c.download_tarball_to("o/r", "abc", io.BytesIO())
    assert e.value.status == 404


def test_stream_does_not_buffer_whole_body():
    chunk = b"y" * (256 * 1024)
    n = 40  # ~10 MB

    def gen():
        for _ in range(n):
            yield chunk

    class Sink(io.RawIOBase):
        size = 0

        def writable(self):
            return True

        def write(self, b):
            self.size += len(b)
            return len(b)

    c = _mock_client(lambda r: httpx.Response(200, content=gen()))
    sink = Sink()
    tracemalloc.start()
    try:
        c.download_tarball_to("o/r", "abc", sink)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert sink.size == n * len(chunk)
    assert peak < sink.size / 2


def test_ingest_uses_temp_file_and_closes_it(db, setup, monkeypatch):
    import tempfile

    org, repo = setup
    set_fake_github_data(_data(repo, False))
    made = []
    real = tempfile.TemporaryFile

    def spy(*a, **k):
        f = real(*a, **k)
        made.append(f)
        return f

    monkeypatch.setattr("app.services.ingest.tempfile.TemporaryFile", spy)
    ingest_repo(db, org.id, repo.id, kind="full")
    assert len(made) == 1 and made[0].closed


def test_temp_file_closed_when_parsing_fails(db, setup, monkeypatch):
    import tempfile

    org, repo = setup
    data = _data(repo, False)
    data["tarballs"][f"{repo.full_name}@sha1"] = b"not a tarball"
    set_fake_github_data(data)
    made = []
    real = tempfile.TemporaryFile
    monkeypatch.setattr("app.services.ingest.tempfile.TemporaryFile",
                        lambda *a, **k: made.append(real(*a, **k)) or made[-1])
    with pytest.raises(Exception):  # noqa: B017 - tarfile.ReadError
        ingest_repo(db, org.id, repo.id, kind="full")
    assert made and made[0].closed


# ---- (c) atomic webhook dedupe ----

def _push(repo, delivery):
    return {"ref": "refs/heads/main", "before": "b" * 40, "after": "a" * 40,
            "commits": [{"added": ["src/a.py"]}],
            "repository": {"id": repo.github_repo_id}}, delivery


def test_same_delivery_enqueues_once_and_new_delivery_enqueues_again(db, setup, delays):
    _, repo = setup
    p, _ = _push(repo, "x")
    assert webhook_events.handle_push(db, p, "dlv-1") == "handled"
    assert webhook_events.handle_push(db, p, "dlv-1") == "ignored"
    assert len(delays) == 1
    assert webhook_events.handle_push(db, p, "dlv-2") == "handled"
    assert len(delays) == 2


def test_concurrent_identical_deliveries_enqueue_one_job(db, setup, delays):
    org, repo = setup
    p, _ = _push(repo, "x")
    n = 8
    barrier = threading.Barrier(n)
    results, errors = [], []

    def worker():
        s = SessionLocal()
        try:
            barrier.wait()
            results.append(webhook_events.handle_push(s, p, "dlv-race"))
        except Exception as e:  # noqa: BLE001
            errors.append(e)
        finally:
            s.close()

    ts = [threading.Thread(target=worker) for _ in range(n)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert not errors
    assert sorted(results).count("handled") == 1 and results.count("ignored") == n - 1
    db.expire_all()
    assert db.scalar(select(func.count()).select_from(IngestionJob)
                     .where(IngestionJob.org_id == org.id)) == 1
    assert len(delays) == 1


def test_issue_event_dedupe_by_delivery(db, setup, delays):
    _, repo = setup
    p = {"action": "opened", "issue": {"number": 5}, "repository": {"id": repo.github_repo_id}}
    assert webhook_events.handle_issue_event(db, "issues", p, "i-1") == "handled"
    assert webhook_events.handle_issue_event(db, "issues", p, "i-1") == "ignored"
    assert len(delays) == 1


def test_dedupe_is_per_repository(db, make_user, make_org, make_repo, delays):
    o1, o2 = make_org(make_user()), make_org(make_user())
    r1, r2 = make_repo(o1), make_repo(o2, full_name="o/x")
    for r in (r1, r2):
        p = {"action": "opened", "issue": {"number": 5}, "repository": {"id": r.github_repo_id}}
        assert webhook_events.handle_issue_event(db, "issues", p, "same") == "handled"
    assert len(delays) == 2
    assert {j.org_id for j in db.scalars(select(IngestionJob))} == {o1.id, o2.id}


def test_broker_failure_marks_job_failed(db, setup, monkeypatch):
    from app.workers import tasks

    org, repo = setup

    def boom(*a):
        raise RuntimeError("broker down")

    monkeypatch.setattr(tasks.run_ingestion_job, "delay", boom)
    p = {"action": "opened", "issue": {"number": 1}, "repository": {"id": repo.github_repo_id}}
    webhook_events.handle_issue_event(db, "issues", p, "b-1")
    db.expire_all()
    (job,) = db.scalars(select(IngestionJob).where(IngestionJob.org_id == org.id))
    assert job.status == "failed"
    assert job.dedupe_key is None  # freed so a GitHub redelivery of the same id can retry
    monkeypatch.undo()
    delays = []
    monkeypatch.setattr(tasks.run_ingestion_job, "delay", lambda *a: delays.append(a))
    assert webhook_events.handle_issue_event(db, "issues", p, "b-1") == "handled"
    assert len(delays) == 1


def test_stream_aborts_past_byte_cap(monkeypatch):
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "max_tarball_bytes", 100_000)
    c = _mock_client(lambda r: httpx.Response(200, content=b"x" * 600_000))
    with pytest.raises(GitHubError):
        c.download_tarball_to("o/r", "abc", io.BytesIO())
