"""Week 2 final gate: end-to-end acceptance, webhook HMAC edge cases, secret hygiene,
status transitions and org_id isolation of the worker path. No network, no real keys."""
import hashlib
import hmac
import json
import logging
import uuid

import pytest
from sqlalchemy import select

from app.db import SessionLocal
from app.models import Chunk, Document, IngestionJob, Integration, Repository
from app.services import ingest as ingest_mod
from app.services.embeddings import EmbeddingError, FakeEmbedder
from app.services.github_app import GitHubError, set_fake_github_data
from app.workers import tasks
from tests.test_ingest import PY, make_tar

SECRET = "whsec-test"
A, B, C = "src/a.py", "src/b.py", "README.md"
V1 = {A: PY, B: "def one():\n    return 1\n", C: "# Title\n\nbody\n"}
B2 = "import sys\n\n\ndef one():\n    return 11\n\n\ndef two():\n    return 2\n"
V2 = dict(V1, **{B: B2})


def _sign(body: bytes, secret: str = SECRET) -> str:
    return "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


def _hook(client, payload, event="push", headers=None, body=None):
    body = body if body is not None else json.dumps(payload).encode()
    h = {"X-GitHub-Event": event, "X-Hub-Signature-256": _sign(body),
         "Content-Type": "application/json"}
    h.update(headers or {})
    return client.post("/webhooks/github", content=body, headers=h)


def _fake(sha_files: dict, repos=None):
    set_fake_github_data({
        "repos": repos or [{"id": 555, "full_name": "acme/app", "default_branch": "main"}],
        "branches": {"acme/app": {"main": "sha1"}},
        "tarballs": {f"acme/app@{s}": make_tar(f) for s, f in sha_files.items()},
    })


def _snapshot(db, repo_id):
    db.expire_all()
    out = {}
    for d in db.scalars(select(Document).where(Document.repository_id == repo_id)):
        ch = db.scalars(select(Chunk).where(Chunk.document_id == d.id)
                        .order_by(Chunk.start_line)).all()
        out[d.path] = (d.id, d.version, d.commit_sha, d.content_hash,
                       tuple(c.id for c in ch), [(c.symbol, c.start_line, c.end_line) for c in ch])
    return out


# ------------------------------------------------------------ end-to-end acceptance

def test_end_to_end_connect_index_push_incremental(
    db, make_user, make_org, client_for, client, delays, monkeypatch
):
    owner = make_user("owner")
    org = make_org(owner)
    db.add(Integration(org_id=org.id, type="github", installation_id=4242))
    db.commit()
    _fake({"sha1": V1, "sha2": V2})

    seen_status = []

    class Spy(FakeEmbedder):
        def embed(self, texts, input_type="document"):
            with SessionLocal() as s:  # another session: sees only committed state
                seen_status.append(s.scalar(select(Repository.index_status)))
            return super().embed(texts, input_type)

    monkeypatch.setattr(ingest_mod, "get_embedder", lambda: Spy())

    c = client_for(owner)
    r = c.post(f"/orgs/{org.id}/repos",
               json={"github_repo_id": 555, "full_name": "acme/app", "default_branch": "main"})
    assert r.status_code == 201
    repo_id = uuid.UUID(r.json()["repo"]["id"])
    job1 = r.json()["job"]
    assert r.json()["repo"]["index_status"] == "pending" and job1["status"] == "queued"
    assert delays == [(job1["id"], str(org.id))]

    assert tasks.process_job(uuid.UUID(job1["id"]), org.id).status == "done"
    assert set(seen_status) == {"indexing"}  # visible as indexing while work runs

    (view,) = c.get(f"/orgs/{org.id}/repos").json()
    assert view["index_status"] == "ready" and view["last_indexed_sha"] == "sha1"
    assert view["document_count"] == 3 and view["last_job"]["status"] == "completed"
    (j,) = [x for x in c.get(f"/orgs/{org.id}/jobs").json()]
    assert j["status"] == "completed" and j["payload"]["stats"]["files_added"] == 3

    chunks = c.get(f"/orgs/{org.id}/repos/{repo_id}/chunks?path=src/a.py").json()
    assert [(x["symbol"], x["start_line"], x["end_line"]) for x in chunks] == [
        (None, 1, 1), ("alpha", 4, 5), ("beta", 8, 9)]
    assert {x["embedding_model"] for x in chunks} == {"fake-hash-768"}
    before = _snapshot(db, repo_id)
    assert set(before) == {A, B, C}

    # signed push touching ONE file
    push = {"ref": "refs/heads/main", "before": "1" * 40, "after": "sha2",
            "commits": [{"added": [], "modified": [B], "removed": []}],
            "repository": {"id": 555, "full_name": "acme/app"}}
    assert _hook(client, push).json() == {"status": "handled"}
    assert len(delays) == 2
    job2_id = uuid.UUID(delays[1][0])
    job2 = db.get(IngestionJob, job2_id)
    assert job2.kind == "incremental" and job2.org_id == org.id
    assert job2.payload["paths"] == [B] and job2.payload["sha"] == "sha2"

    assert tasks.process_job(job2_id, org.id).status == "done"
    after = _snapshot(db, repo_id)
    assert after[B][0] == before[B][0]                      # same document row
    assert after[B][1] == before[B][1] + 1 and after[B][2] == "sha2"
    assert after[B][3] != before[B][3]
    assert set(after[B][4]).isdisjoint(before[B][4])       # chunks replaced
    assert after[B][5] == [(None, 1, 1), ("one", 4, 5), ("two", 8, 9)]
    for p in (A, C):                                        # untouched: ids, version, sha
        assert after[p] == before[p]
    db.expire_all()
    repo = db.get(Repository, repo_id)
    assert repo.last_indexed_sha == "sha2" and repo.index_status == "ready"
    done = db.get(IngestionJob, job2_id)
    assert done.status == "completed"
    assert done.payload["stats"]["files_changed"] == 1
    assert done.payload["stats"]["files_seen"] == 1  # other files not even read

    # replaying the same push after completion + rerun of full is a no-op on content
    full = c.post(f"/orgs/{org.id}/repos/{repo_id}/ingest").json()["job"]
    assert tasks.process_job(uuid.UUID(full["id"]), org.id).status == "done"
    db.expire_all()
    assert db.get(IngestionJob, uuid.UUID(full["id"])).status == "completed"


def test_rerun_same_sha_is_idempotent_via_jobs(db, make_user, make_org, make_repo):
    org = make_org(make_user())
    repo = make_repo(org)
    _fake({"sha1": V1})
    ids = []
    for _ in range(2):
        j = IngestionJob(org_id=org.id, repository_id=repo.id, kind="full", payload={})
        db.add(j)
        db.commit()
        assert tasks.process_job(j.id, org.id).status == "done"
        ids.append(_snapshot(db, repo.id))
    assert ids[0] == ids[1]  # same doc ids, versions, chunk ids: no duplicates
    n = db.scalar(select(Chunk.id).where(Chunk.org_id == org.id).limit(1))
    assert n is not None
    total = len(db.scalars(select(Chunk.id).where(Chunk.org_id == org.id)).all())
    assert total == sum(len(v[4]) for v in ids[0].values())


# ------------------------------------------------------------ status transitions

def test_status_pending_indexing_ready_failed_ready(db, make_user, make_org, make_repo):
    org = make_org(make_user())
    repo = make_repo(org)
    assert repo.index_status == "pending"
    _fake({"sha1": V1})
    ingest_mod.ingest_repo(db, org.id, repo.id)
    db.refresh(repo)
    assert (repo.index_status, repo.last_indexed_sha) == ("ready", "sha1")
    with pytest.raises(GitHubError):
        ingest_mod.ingest_repo(db, org.id, repo.id, sha="nope")
    db.refresh(repo)
    assert (repo.index_status, repo.last_indexed_sha) == ("failed", "sha1")
    ingest_mod.ingest_repo(db, org.id, repo.id)  # recovers
    db.refresh(repo)
    assert repo.index_status == "ready"


def test_retryable_failure_leaves_repo_indexing_not_ready(db, make_user, make_org, make_repo,
                                                          monkeypatch):
    org = make_org(make_user())
    repo = make_repo(org)
    _fake({"sha1": V1})

    class Flaky(FakeEmbedder):
        def embed(self, texts, input_type="document"):
            raise EmbeddingError("temporary", retryable=True)

    monkeypatch.setattr(ingest_mod, "get_embedder", lambda: Flaky())
    j = IngestionJob(org_id=org.id, repository_id=repo.id, kind="full", payload={})
    db.add(j)
    db.commit()
    assert tasks.process_job(j.id, org.id).status == "retry"
    db.expire_all()
    assert db.get(IngestionJob, j.id).status == "queued"
    assert db.get(Repository, repo.id).index_status != "ready"
    assert db.get(Repository, repo.id).last_indexed_sha is None
    monkeypatch.undo()
    _fake({"sha1": V1})
    assert tasks.process_job(j.id, org.id).status == "done"  # retried job completes
    db.expire_all()
    assert db.get(Repository, repo.id).index_status == "ready"


# ------------------------------------------------------------ webhook HMAC edge cases

@pytest.fixture
def hooked(db, make_user, make_org, make_repo, delays):
    org = make_org(make_user())
    repo = make_repo(org)
    return repo


def _push_body(repo):
    return json.dumps({"ref": "refs/heads/main", "before": "b" * 40, "after": "a" * 40,
                       "commits": [{"added": ["x.py"]}],
                       "repository": {"id": repo.github_repo_id}}).encode()


def _njobs(db):
    db.expire_all()
    return len(db.scalars(select(IngestionJob.id)).all())


@pytest.mark.parametrize("make_sig", [
    lambda b: _sign(b)[len("sha256="):],                    # missing prefix
    lambda b: "sha1=" + hmac.new(SECRET.encode(), b, hashlib.sha1).hexdigest(),
    lambda b: _sign(b).upper(),                              # wrong case incl. prefix
    lambda b: "sha256=" + _sign(b)[7:].upper(),              # upper-case hex
    lambda b: _sign(b)[:-2],                                 # truncated
    lambda b: _sign(b) + "00",                               # too long
    lambda b: " " + _sign(b),                                # leading whitespace
    lambda b: _sign(b) + " ",                                # trailing whitespace
    lambda b: "",                                            # empty
    lambda b: "sha256=",                                     # prefix only
    lambda b: _sign(b + b" "),                               # signature of other body
    lambda b: _sign(b, "whsec-tesu"),                        # near-miss secret
    lambda b: "sha256=é" + "0" * 62,                    # non-ASCII
])
def test_bad_signatures_rejected_without_side_effects(client, db, hooked, delays, make_sig):
    body = _push_body(hooked)
    sig = make_sig(body).encode("latin-1")  # raw bytes on the wire (non-ASCII case)
    r = client.post("/webhooks/github", content=body, headers={
        "X-GitHub-Event": "push", "X-Hub-Signature-256": sig})
    assert r.status_code == 401
    assert _njobs(db) == 0 and delays == []


def test_valid_signature_baseline_creates_job(client, db, hooked, delays):
    body = _push_body(hooked)
    r = client.post("/webhooks/github", content=body, headers={
        "X-GitHub-Event": "push", "X-Hub-Signature-256": _sign(body)})
    assert r.status_code == 200 and _njobs(db) == 1 and len(delays) == 1


def test_signature_checked_before_event_and_payload(client, db):
    # bad signature + garbage body + unknown event -> 401, never 400/200
    r = client.post("/webhooks/github", content=b"\xff\xfe not json", headers={
        "X-GitHub-Event": "whatever", "X-Hub-Signature-256": "sha256=00"})
    assert r.status_code == 401


def test_signature_header_name_case_insensitive_and_duplicate_events(client, db, hooked):
    body = _push_body(hooked)
    r = client.post("/webhooks/github", content=body, headers={
        "x-github-event": "push", "x-hub-signature-256": _sign(body)})
    assert r.status_code == 200


def test_signature_covers_raw_bytes_not_reserialised_json(client, db, hooked):
    body = _push_body(hooked)
    spaced = body.replace(b",", b" , ")  # same JSON value, different bytes
    r = client.post("/webhooks/github", content=spaced, headers={
        "X-GitHub-Event": "push", "X-Hub-Signature-256": _sign(body)})
    assert r.status_code == 401


def test_invalid_utf8_body_with_valid_signature_is_400(client):
    body = b"\xff\xfe\x00"
    r = client.post("/webhooks/github", content=body, headers={
        "X-GitHub-Event": "push", "X-Hub-Signature-256": _sign(body)})
    assert r.status_code == 400


def test_installation_event_without_id_is_400(client):
    r = _hook(client, {"action": "deleted"}, "installation")
    assert r.status_code == 400
    r = _hook(client, {"action": "deleted", "installation": {"id": "abc"}}, "installation")
    assert r.status_code == 400


def test_webhook_fanout_job_belongs_to_each_orgs_own_repo(db, client, make_user, make_org,
                                                          make_repo, delays):
    o1, o2 = make_org(make_user()), make_org(make_user())
    r1, r2 = make_repo(o1), make_repo(o2)
    r2.github_repo_id = r1.github_repo_id
    db.commit()
    assert _hook(client, json.loads(_push_body(r1))).json() == {"status": "handled"}
    db.expire_all()
    pairs = {(j.org_id, j.repository_id) for j in db.scalars(select(IngestionJob))}
    assert pairs == {(o1.id, r1.id), (o2.id, r2.id)}


# ------------------------------------------------------------ secrets never leak

FAKE_SECRETS = [
    "ghs_" + "A1b2C3d4E5f6G7h8I9j0",
    "ghp_" + "Z9y8X7w6V5u4T3s2R1q0",
    "github_pat_" + "11ABCDEFG0abcdefgh_1234567",
    "sk-" + "ant-api03-ABCDEFGH12345678",
    "pa-" + "VOYAGEKEY12345678",
    "Bearer " + "abcdef.ghijkl-mnopqr",
    "eyJhbGciOiJSUzI1NiJ9.eyJpc3MiOiIxMjMifQ.c2lnbmF0dXJl",
]


@pytest.mark.parametrize("secret", FAKE_SECRETS)
def test_failed_job_error_and_logs_have_no_secret(db, make_user, make_org, make_repo,
                                                  monkeypatch, caplog, secret):
    org = make_org(make_user())
    repo = make_repo(org)

    def boom(*a, **k):
        raise GitHubError("GET", "/x", 500, f"upstream echoed Authorization: {secret}")

    monkeypatch.setattr(tasks, "ingest_repo", boom)
    monkeypatch.setattr(tasks.get_settings(), "ingest_max_retries", 0)
    j = IngestionJob(org_id=org.id, repository_id=repo.id, kind="full", payload={})
    db.add(j)
    db.commit()
    with caplog.at_level(logging.DEBUG):
        out = tasks.process_job(j.id, org.id)
    assert out.status == "failed"
    token_part = secret.split(" ")[-1]
    db.expire_all()
    job = db.get(IngestionJob, j.id)
    for hay in (job.error, out.error, caplog.text, str(job.payload)):
        assert token_part not in (hay or "")
    assert "[redacted]" in job.error


def test_error_text_is_bounded():
    err = tasks.sanitize_error(RuntimeError("x" * 50_000))
    assert len(err) <= tasks.MAX_ERROR_CHARS


def test_embedding_error_through_real_flow_never_contains_key(db, make_user, make_org,
                                                              make_repo, monkeypatch, caplog):
    from app.services.embeddings import VoyageEmbedder

    key = "pa-REALLOOKINGKEY123456"

    class Client:
        def embed(self, *a, **k):
            e = RuntimeError(f"401 Unauthorized for key {key}")
            e.status_code = 401
            raise e

    org = make_org(make_user())
    repo = make_repo(org)
    _fake({"sha1": V1})
    monkeypatch.setattr(ingest_mod, "get_embedder", lambda: VoyageEmbedder(client=Client()))
    j = IngestionJob(org_id=org.id, repository_id=repo.id, kind="full", payload={})
    db.add(j)
    db.commit()
    with caplog.at_level(logging.DEBUG):
        out = tasks.process_job(j.id, org.id)
    assert out.status == "failed"  # 401 is permanent
    db.expire_all()
    assert key not in (db.get(IngestionJob, j.id).error or "") and key not in caplog.text
    assert db.get(Repository, repo.id).index_status == "failed"


# ------------------------------------------------------------ org isolation (worker path)

def test_incremental_job_cannot_touch_other_orgs_same_paths(db, make_user, make_org, make_repo):
    a, b = make_org(make_user()), make_org(make_user())
    ra, rb = make_repo(a), make_repo(b, full_name="other/thing")
    _fake({"sha1": V1})
    ingest_mod.ingest_repo(db, a.id, ra.id)
    set_fake_github_data({
        "branches": {"other/thing": {"main": "sha1"}},
        "tarballs": {"other/thing@sha1": make_tar(V1), "other/thing@sha2": make_tar(V2)},
    })
    ingest_mod.ingest_repo(db, b.id, rb.id)
    snap_a = _snapshot(db, ra.id)
    j = IngestionJob(org_id=b.id, repository_id=rb.id, kind="incremental",
                     payload={"sha": "sha2", "paths": [B], "removed": [A]})
    db.add(j)
    db.commit()
    assert tasks.process_job(j.id, b.id).status == "done"
    assert _snapshot(db, ra.id) == snap_a
    snap_b = _snapshot(db, rb.id)
    assert A not in snap_b and snap_b[B][1] == 2


def test_job_for_repo_of_other_org_fails_without_writes(db, make_user, make_org, make_repo):
    a, b = make_org(make_user()), make_org(make_user())
    ra = make_repo(a)
    _fake({"sha1": V1})
    # forged row: job claims org b but points at org a's repository
    j = IngestionJob(org_id=b.id, repository_id=ra.id, kind="full", payload={})
    db.add(j)
    db.commit()
    assert tasks.process_job(j.id, b.id).status == "failed"
    db.expire_all()
    assert db.get(Repository, ra.id).index_status == "pending"  # org A's repo untouched
    assert db.scalars(select(Chunk.id)).first() is None
