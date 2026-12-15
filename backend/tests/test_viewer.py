"""Code viewer: file content, stale flag, lazy cached blame, org isolation."""

import pytest

from app.models import BlameCache, Document
from app.services.github_app import set_fake_github_data

SHA = "abcdef0123456789" * 2 + "abcdef01"
RANGES = [
    {
        "start_line": 1,
        "end_line": 2,
        "author": "Ada",
        "login": "ada",
        "date": "2026-01-02T03:04:05Z",
        "commit_sha": "c" * 40,
        "message_summary": "init",
    },
    {
        "start_line": 3,
        "end_line": 3,
        "author": "Bob",
        "login": None,
        "date": "2026-02-02T03:04:05Z",
        "commit_sha": "d" * 40,
        "message_summary": "fix",
    },
]


@pytest.fixture
def world(db, make_user, make_org, make_repo):
    owner = make_user()
    org = make_org(owner)
    repo = make_repo(org)
    db.add(
        Document(
            org_id=org.id,
            repository_id=repo.id,
            source_type="code",
            path="a/b.py",
            content_hash="h",
            commit_sha=SHA,
            content="l1\nl2\nl3\n",
            meta={"language": "python"},
        )
    )
    db.commit()
    return owner, org, repo


def url(org, repo, what):
    return f"/orgs/{org.id}/repos/{repo.id}/{what}"


def test_file_ok_and_stale(db, client_for, world):
    owner, org, repo = world
    c = client_for(owner)
    r = c.get(url(org, repo, "file"), params={"path": "a/b.py", "sha": SHA})
    assert r.status_code == 200
    assert r.json() == {
        "path": "a/b.py",
        "sha": SHA,
        "content": "l1\nl2\nl3\n",
        "language": "python",
        "line_count": 3,
        "repo": "acme/app",
        "stale": False,
        "source_type": "code",
        "url": None,
        "title": None,
    }
    r = c.get(url(org, repo, "file"), params={"path": "a/b.py", "sha": SHA[:7]})
    assert r.json()["stale"] is False
    r = c.get(url(org, repo, "file"), params={"path": "a/b.py", "sha": "1" * 40})
    assert r.json()["stale"] is True and r.json()["content"]


def test_file_not_found_and_validation(db, client_for, world):
    owner, org, repo = world
    c = client_for(owner)
    assert c.get(url(org, repo, "file"), params={"path": "nope.py", "sha": SHA}).status_code == 404
    assert c.get(url(org, repo, "file"), params={"path": "a/b.py", "sha": "zz"}).status_code == 422
    assert c.get(url(org, repo, "file"), params={"path": "x" * 501, "sha": SHA}).status_code == 422
    assert c.get(url(org, repo, "file"), params={"sha": SHA}).status_code == 422


def test_issue_documents_are_not_served(db, client_for, world):
    owner, org, repo = world
    db.add(
        Document(
            org_id=org.id,
            repository_id=repo.id,
            source_type="issue",
            path="issues/1",
            content_hash="h",
            commit_sha=SHA,
            content="secret issue",
        )
    )
    db.commit()
    r = client_for(owner).get(url(org, repo, "file"), params={"path": "issues/1", "sha": SHA})
    assert r.status_code == 404  # no url stored: nothing to link to


def test_issue_and_pr_return_github_url_not_404(db, client_for, world):
    owner, org, repo = world
    for st, path, u in (
        ("issue", "issues/7", "https://github.com/o/r/issues/7"),
        ("pr", "pulls/8", "https://github.com/o/r/pull/8"),
        ("issue", "issues/9", "javascript:alert(1)"),
    ):
        db.add(Document(org_id=org.id, repository_id=repo.id, source_type=st, path=path,
                        content_hash="h", url=u, title="T", body="secret body"))
    db.commit()
    c = client_for(owner)
    r = c.get(url(org, repo, "file"), params={"path": "issues/7", "sha": SHA})
    assert r.status_code == 200
    j = r.json()
    assert j["url"] == "https://github.com/o/r/issues/7" and j["source_type"] == "issue"
    assert j["content"] == "" and j["title"] == "T" and "secret" not in r.text
    r = c.get(url(org, repo, "file"), params={"path": "pulls/8", "sha": SHA})
    assert r.json()["source_type"] == "pr"
    # non-https urls are never returned
    assert c.get(url(org, repo, "file"), params={"path": "issues/9", "sha": SHA}).status_code == 404
    # code files unchanged
    r = c.get(url(org, repo, "file"), params={"path": "a/b.py", "sha": SHA})
    assert r.json()["url"] is None and r.json()["source_type"] == "code"


def test_issue_url_is_org_scoped(db, client_for, make_user, make_org, make_repo, world):
    owner, org, repo = world
    db.add(Document(org_id=org.id, repository_id=repo.id, source_type="issue", path="issues/1",
                    content_hash="h", url="https://github.com/o/r/issues/1"))
    db.commit()
    other = make_user()
    org2 = make_org(other)
    r = client_for(other).get(url(org2, repo, "file"), params={"path": "issues/1", "sha": SHA})
    assert r.status_code == 404


def test_org_isolation(db, client_for, make_user, make_org, make_repo, world):
    owner, org, repo = world
    other = make_user()
    other_org = make_org(other)
    oc = client_for(other)
    p = {"path": "a/b.py", "sha": SHA}
    assert oc.get(url(org, repo, "file"), params=p).status_code == 403  # not a member
    assert oc.get(url(other_org, repo, "file"), params=p).status_code == 404  # foreign repo id
    assert oc.get(url(other_org, repo, "blame"), params=p).status_code == 404
    # same path in the other org's own repo is not reachable through our repo and vice versa
    other_repo = make_repo(other_org, "evil/x")
    db.add(
        Document(
            org_id=other_org.id,
            repository_id=other_repo.id,
            source_type="code",
            path="a/b.py",
            content_hash="h",
            commit_sha=SHA,
            content="OTHER",
        )
    )
    db.commit()
    assert client_for(owner).get(url(org, repo, "file"), params=p).json()["content"] != "OTHER"
    assert client_for(owner).get(url(org, other_repo, "file"), params=p).status_code == 404


def test_blame_fetch_then_cache(db, client_for, world, monkeypatch):
    owner, org, repo = world
    set_fake_github_data({"blame": {f"acme/app@{SHA}:a/b.py": RANGES}})
    from app.services import viewer

    calls = []
    real = viewer.get_github_client

    def counting(inst):
        cl = real(inst)
        orig = cl.get_blame
        cl.get_blame = lambda *a: (calls.append(a), orig(*a))[1]
        return cl

    monkeypatch.setattr(viewer, "get_github_client", counting)
    c = client_for(owner)
    p = {"path": "a/b.py", "sha": SHA}
    r1 = c.get(url(org, repo, "blame"), params=p)
    assert r1.status_code == 200
    body = r1.json()
    assert body["cached"] is False and body["sha"] == SHA and body["path"] == "a/b.py"
    assert body["ranges"] == RANGES
    r2 = c.get(url(org, repo, "blame"), params={"path": "a/b.py", "sha": SHA[:7]})
    assert r2.json()["cached"] is True and r2.json()["ranges"] == RANGES
    assert len(calls) == 1
    db.expire_all()
    row = db.query(BlameCache).one()
    assert row.org_id == org.id and row.commit_sha == SHA and row.path == "a/b.py"


def test_blame_github_failure_502_not_cached(db, client_for, world):
    owner, org, repo = world
    set_fake_github_data({"blame": {}})
    r = client_for(owner).get(url(org, repo, "blame"), params={"path": "a/b.py", "sha": SHA})
    assert r.status_code == 502
    assert r.json()["detail"] == "Could not fetch blame from GitHub"
    db.expire_all()
    assert db.query(BlameCache).count() == 0


def test_blame_cache_is_org_scoped(db, client_for, make_user, make_org, make_repo, world):
    owner, org, repo = world
    set_fake_github_data({"blame": {f"acme/app@{SHA}:a/b.py": RANGES}})
    client_for(owner).get(url(org, repo, "blame"), params={"path": "a/b.py", "sha": SHA})
    other = make_user()
    other_org = make_org(other)
    other_repo = make_repo(other_org, "acme/app")
    set_fake_github_data({"blame": {}})
    r = client_for(other).get(
        url(other_org, other_repo, "blame"), params={"path": "a/b.py", "sha": SHA}
    )
    assert r.status_code == 502  # did not read the first org's cache row
