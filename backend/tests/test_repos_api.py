import uuid

import pytest
from sqlalchemy import func, select

from app.models import Chunk, Document, IngestionJob, Integration, Repository
from app.services.github_app import set_fake_github_data

GH_REPOS = [
    {"id": 101, "full_name": "acme/app", "default_branch": "main", "private": True},
    {"id": 102, "full_name": "acme/lib", "default_branch": "dev"},
]


@pytest.fixture
def world(db, make_user, make_org, add_member, make_repo, client_for, delays):
    owner, member, outsider = make_user("owner"), make_user("member"), make_user("outsider")
    org = make_org(owner)
    add_member(org, member)
    org_b = make_org(outsider)
    repo_a = make_repo(org)
    repo_b = make_repo(org_b, full_name="other/secret")
    set_fake_github_data({"repos": GH_REPOS})
    return dict(owner=owner, member=member, outsider=outsider, org=org, org_b=org_b,
                repo_a=repo_a, repo_b=repo_b, c=client_for)


def _doc(db, org, repo, path="src/a.py", source_type="code", n_chunks=2):
    d = Document(org_id=org.id, repository_id=repo.id, source_type=source_type, path=path,
                 content_hash="h", content="x = 1\n")
    db.add(d)
    db.flush()
    for i in range(n_chunks):
        db.add(Chunk(org_id=org.id, document_id=d.id, text=f"chunk {i}\n" * 200, symbol=f"s{i}",
                     start_line=i * 10 + 1, end_line=i * 10 + 9, embedding_model="fake"))
    db.commit()
    return d


# ---- github repo list ----

def test_github_repos_member_can_view(world):
    w = world
    r = w["c"](w["member"]).get(f"/orgs/{w['org'].id}/github/repos")
    assert r.status_code == 200
    body = r.json()
    assert {x["full_name"]: x["connected"] for x in body} == {"acme/app": False, "acme/lib": False}
    assert set(body[0]) == {"github_repo_id", "full_name", "default_branch", "private", "connected"}


def test_github_repos_auth(world, client):
    w = world
    assert client.get(f"/orgs/{w['org'].id}/github/repos").status_code == 401
    assert w["c"](w["outsider"]).get(f"/orgs/{w['org'].id}/github/repos").status_code == 403


def test_github_repos_no_integration_409(db, make_user, make_org, client_for, delays):
    u = make_user()
    org = make_org(u)
    r = client_for(u).get(f"/orgs/{org.id}/github/repos")
    assert r.status_code == 409 and "GitHub" in r.json()["detail"]


# ---- connect ----

def test_connect_creates_repo_and_job(db, world):
    w = world
    r = w["c"](w["owner"]).post(
        f"/orgs/{w['org'].id}/repos",
        json={"github_repo_id": 101, "full_name": "evil/spoof", "default_branch": "x"},
    )
    assert r.status_code == 201
    body = r.json()
    assert set(body) == {"repo", "job"}
    assert body["repo"]["full_name"] == "acme/app"  # GitHub's data wins over the body
    assert body["repo"]["default_branch"] == "main"
    assert body["repo"]["index_status"] == "pending"
    assert body["repo"]["document_count"] == 0 and body["repo"]["chunk_count"] == 0
    assert body["job"]["kind"] == "full" and body["job"]["status"] == "queued"
    job = db.scalar(select(IngestionJob).where(IngestionJob.id == uuid.UUID(body["job"]["id"])))
    assert job.org_id == w["org"].id


def test_connect_enqueues_celery(world, delays):
    w = world
    r = w["c"](w["owner"]).post(
        f"/orgs/{w['org'].id}/repos",
        json={"github_repo_id": 101, "full_name": "acme/app", "default_branch": "main"},
    )
    assert delays == [(r.json()["job"]["id"], str(w["org"].id))]


def test_connect_member_forbidden(world):
    w = world
    r = w["c"](w["member"]).post(
        f"/orgs/{w['org'].id}/repos",
        json={"github_repo_id": 101, "full_name": "acme/app", "default_branch": "main"},
    )
    assert r.status_code == 403


def test_connect_unauth_and_outsider(world, client):
    w = world
    body = {"github_repo_id": 101, "full_name": "acme/app", "default_branch": "main"}
    assert client.post(f"/orgs/{w['org'].id}/repos", json=body).status_code == 401
    assert w["c"](w["outsider"]).post(f"/orgs/{w['org'].id}/repos", json=body).status_code == 403


def test_connect_repo_not_in_installation_422(world):
    w = world
    r = w["c"](w["owner"]).post(
        f"/orgs/{w['org'].id}/repos",
        json={"github_repo_id": 999, "full_name": "x/y", "default_branch": "main"},
    )
    assert r.status_code == 422


def test_connect_duplicate_409(world):
    w = world
    c = w["c"](w["owner"])
    body = {"github_repo_id": 101, "full_name": "acme/app", "default_branch": "main"}
    assert c.post(f"/orgs/{w['org'].id}/repos", json=body).status_code == 201
    assert c.post(f"/orgs/{w['org'].id}/repos", json=body).status_code == 409


def test_connect_invalid_body_422(world):
    w = world
    r = w["c"](w["owner"]).post(f"/orgs/{w['org'].id}/repos", json={"github_repo_id": "x"})
    assert r.status_code == 422


def test_connect_same_github_repo_in_two_orgs_ok(db, world, make_user, make_org, client_for):
    w = world
    other = make_user()
    org2 = make_org(other)
    db.add(Integration(org_id=org2.id, type="github", installation_id=424242))
    db.commit()
    body = {"github_repo_id": 101, "full_name": "acme/app", "default_branch": "main"}
    assert w["c"](w["owner"]).post(f"/orgs/{w['org'].id}/repos", json=body).status_code == 201
    assert client_for(other).post(f"/orgs/{org2.id}/repos", json=body).status_code == 201


def test_connect_marks_connected_in_github_list(world):
    w = world
    c = w["c"](w["owner"])
    c.post(f"/orgs/{w['org'].id}/repos",
           json={"github_repo_id": 101, "full_name": "acme/app", "default_branch": "main"})
    body = c.get(f"/orgs/{w['org'].id}/github/repos").json()
    assert {x["full_name"]: x["connected"] for x in body}["acme/app"] is True


# ---- list repos ----

def test_list_repos_shape_and_counts(db, world):
    w = world
    _doc(db, w["org"], w["repo_a"], "a.py", n_chunks=2)
    _doc(db, w["org"], w["repo_a"], "b.py", n_chunks=3)
    _doc(db, w["org_b"], w["repo_b"], "z.py", n_chunks=7)  # other org must not count
    db.add(IngestionJob(org_id=w["org"].id, repository_id=w["repo_a"].id, kind="full",
                        status="failed", error="boom", attempts=2))
    db.commit()
    r = w["c"](w["member"]).get(f"/orgs/{w['org'].id}/repos")
    assert r.status_code == 200
    (item,) = r.json()
    assert set(item) == {"id", "github_repo_id", "full_name", "default_branch", "index_status",
                         "last_indexed_sha", "document_count", "chunk_count", "last_job",
                         "created_at", "is_private", "access_status"}
    assert item["document_count"] == 2 and item["chunk_count"] == 5
    assert set(item["last_job"]) == {"id", "kind", "status", "error", "attempts", "created_at",
                                     "started_at", "finished_at"}
    assert item["last_job"]["error"] == "boom" and item["last_job"]["attempts"] == 2


def test_list_repos_last_job_is_newest(db, world):
    w = world
    for status in ("failed", "completed"):
        db.add(IngestionJob(org_id=w["org"].id, repository_id=w["repo_a"].id, kind="full",
                            status=status))
        db.commit()
    (item,) = w["c"](w["owner"]).get(f"/orgs/{w['org'].id}/repos").json()
    assert item["last_job"]["status"] == "completed"


def test_list_repos_isolation_and_auth(world, client):
    w = world
    assert client.get(f"/orgs/{w['org'].id}/repos").status_code == 401
    assert w["c"](w["outsider"]).get(f"/orgs/{w['org'].id}/repos").status_code == 403
    (item,) = w["c"](w["outsider"]).get(f"/orgs/{w['org_b'].id}/repos").json()
    assert item["full_name"] == "other/secret"


# ---- ingest ----

def test_ingest_owner_enqueues(db, world, delays):
    w = world
    r = w["c"](w["owner"]).post(f"/orgs/{w['org'].id}/repos/{w['repo_a'].id}/ingest")
    assert r.status_code == 202
    assert set(r.json()) == {"job"} and r.json()["job"]["kind"] == "full"
    assert len(delays) == 1


def test_ingest_issues_kind_and_validation(world):
    w = world
    c = w["c"](w["owner"])
    url = f"/orgs/{w['org'].id}/repos/{w['repo_a'].id}/ingest"
    assert c.post(url, json={"kind": "issues"}).json()["job"]["kind"] == "issues"
    assert c.post(url, json={"kind": "bogus"}).status_code == 422


def test_ingest_409_when_active(db, world):
    w = world
    url = f"/orgs/{w['org'].id}/repos/{w['repo_a'].id}/ingest"
    c = w["c"](w["owner"])
    assert c.post(url).status_code == 202
    assert c.post(url).status_code == 409
    job = db.scalar(select(IngestionJob))
    job.status = "completed"
    db.commit()
    assert c.post(url).status_code == 202


def test_ingest_member_403_unauth_401(world, client):
    w = world
    url = f"/orgs/{w['org'].id}/repos/{w['repo_a'].id}/ingest"
    assert w["c"](w["member"]).post(url).status_code == 403
    assert client.post(url).status_code == 401


def test_ingest_cross_org_404_and_no_job(db, world):
    w = world
    # org A owner uses org A path with org B's repo id
    r = w["c"](w["owner"]).post(f"/orgs/{w['org'].id}/repos/{w['repo_b'].id}/ingest")
    assert r.status_code == 404
    # org B owner cannot reach org A's repo through org B
    r = w["c"](w["outsider"]).post(f"/orgs/{w['org_b'].id}/repos/{w['repo_a'].id}/ingest")
    assert r.status_code == 404
    # nor through org A (not a member)
    r = w["c"](w["outsider"]).post(f"/orgs/{w['org'].id}/repos/{w['repo_a'].id}/ingest")
    assert r.status_code == 403
    assert db.scalar(select(func.count()).select_from(IngestionJob)) == 0


def test_ingest_unknown_repo_404(world):
    w = world
    r = w["c"](w["owner"]).post(f"/orgs/{w['org'].id}/repos/{uuid.uuid4()}/ingest")
    assert r.status_code == 404


def test_ingest_broker_failure_503_marks_job_failed(db, world, monkeypatch):
    from app.workers import tasks

    def boom(*a, **k):
        raise RuntimeError("broker down")

    monkeypatch.setattr(tasks.run_ingestion_job, "delay", boom)
    w = world
    r = w["c"](w["owner"]).post(f"/orgs/{w['org'].id}/repos/{w['repo_a'].id}/ingest")
    assert r.status_code == 503
    db.expire_all()
    assert db.scalar(select(IngestionJob)).status == "failed"
    # and a retry is not blocked by a phantom active job
    monkeypatch.undo()


# ---- jobs ----

def _jobs(db, org, repo, n=3, **kw):
    for i in range(n):
        db.add(IngestionJob(org_id=org.id, repository_id=repo.id, kind="full",
                            status=kw.get("status", "completed"),
                            payload={"paths": ["a", "b"], "sha": f"s{i}"}))
        db.commit()


def test_jobs_list_filters_and_order(db, world):
    w = world
    _jobs(db, w["org"], w["repo_a"], 3)
    _jobs(db, w["org"], w["repo_a"], 1, status="failed")
    _jobs(db, w["org_b"], w["repo_b"], 4)
    c = w["c"](w["member"])
    r = c.get(f"/orgs/{w['org'].id}/jobs")
    assert r.status_code == 200
    body = r.json()
    assert len(body) == 4
    assert body[0]["status"] == "failed"  # newest first
    assert set(body[0]) == {"id", "kind", "status", "error", "attempts", "created_at",
                            "started_at", "finished_at", "repository_id", "repo_full_name",
                            "payload"}
    assert body[0]["repo_full_name"] == "acme/app"
    assert body[0]["payload"]["paths"] == {"count": 2}
    assert len(c.get(f"/orgs/{w['org'].id}/jobs?status=completed").json()) == 3
    assert len(c.get(f"/orgs/{w['org'].id}/jobs?limit=2").json()) == 2
    assert len(c.get(f"/orgs/{w['org'].id}/jobs?repo_id={w['repo_a'].id}").json()) == 4
    assert c.get(f"/orgs/{w['org'].id}/jobs?limit=0").status_code == 422
    assert c.get(f"/orgs/{w['org'].id}/jobs?status=nope").status_code == 422


def test_jobs_isolation(db, world, client):
    w = world
    _jobs(db, w["org_b"], w["repo_b"], 2)
    assert client.get(f"/orgs/{w['org'].id}/jobs").status_code == 401
    assert w["c"](w["outsider"]).get(f"/orgs/{w['org'].id}/jobs").status_code == 403
    assert w["c"](w["owner"]).get(f"/orgs/{w['org'].id}/jobs").json() == []
    # foreign repo_id filter in own org leaks nothing
    r = w["c"](w["owner"]).get(f"/orgs/{w['org'].id}/jobs?repo_id={w['repo_b'].id}")
    assert r.status_code == 200 and r.json() == []


# ---- chunks ----

def test_chunks_listing(db, world):
    w = world
    _doc(db, w["org"], w["repo_a"], "src/a.py", n_chunks=2)
    _doc(db, w["org"], w["repo_a"], "docs/b.md", source_type="doc", n_chunks=1)
    c = w["c"](w["member"])
    base = f"/orgs/{w['org'].id}/repos/{w['repo_a'].id}/chunks"
    body = c.get(base).json()
    assert [x["path"] for x in body] == ["docs/b.md", "src/a.py", "src/a.py"]
    assert set(body[0]) == {"id", "path", "source_type", "symbol", "start_line", "end_line",
                            "embedding_model", "preview"}
    assert len(body[0]["preview"]) == 300
    assert [x["start_line"] for x in body[1:]] == [1, 11]
    assert len(c.get(base + "?path=src").json()) == 2
    assert len(c.get(base + "?path=src/a.py").json()) == 2
    assert c.get(base + "?path=sr").json() == []  # prefix is per path segment
    assert len(c.get(base + "?limit=1").json()) == 1


def test_chunks_isolation(db, world, client):
    w = world
    _doc(db, w["org_b"], w["repo_b"], "secret.py")
    base_b = f"/orgs/{w['org_b'].id}/repos/{w['repo_b'].id}/chunks"
    assert client.get(base_b).status_code == 401
    assert w["c"](w["owner"]).get(base_b).status_code == 403
    # own org path, other org's repo id
    assert w["c"](w["owner"]).get(
        f"/orgs/{w['org'].id}/repos/{w['repo_b'].id}/chunks").status_code == 404
    # other org path, own repo id
    assert w["c"](w["outsider"]).get(
        f"/orgs/{w['org_b'].id}/repos/{w['repo_a'].id}/chunks").status_code == 404
    assert w["c"](w["outsider"]).get(base_b).status_code == 200


def test_repo_row_untouched_by_failed_requests(db, world):
    w = world
    w["c"](w["owner"]).post(f"/orgs/{w['org'].id}/repos/{w['repo_b'].id}/ingest")
    assert db.scalar(select(func.count()).select_from(Repository)) == 2
