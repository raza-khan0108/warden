import pytest
from sqlalchemy import select

from app.mcp import gateway
from app.models import Repository, ToolCall
from app.services import public_repos as pr
from app.services.github_app import set_fake_github_data


@pytest.fixture(autouse=True)
def _reset_limits():
    pr.reset_rate_limit()
    yield
    pr.reset_rate_limit()


OK = [
    ("https://github.com/octo/hello", ("octo", "hello")),
    ("https://github.com/octo/hello/", ("octo", "hello")),
    ("https://www.github.com/octo/hello", ("octo", "hello")),
    ("https://github.com/octo/hello.git", ("octo", "hello")),
    ("https://github.com/octo/hello/tree/main/src", ("octo", "hello")),
    ("  https://GitHub.com/octo/hello  ", ("octo", "hello")),
    ("octo/hello", ("octo", "hello")),
    ("octo/hello.git", ("octo", "hello")),
    ("https://github.com/octo/hello?tab=readme#top", ("octo", "hello")),
    ("https://github.com/a-b/x.y_z-1", ("a-b", "x.y_z-1")),
]
BAD = [
    "", "   ", "file:///etc/passwd", "http://github.com/octo/hello",
    "ftp://github.com/octo/hello", "git@github.com:octo/hello.git",
    "https://evil.com/github.com/x", "https://evil.com/octo/hello",
    "https://github.com.evil.com/octo/hello", "https://api.github.com/octo/hello",
    "https://user@github.com/octo/hello", "https://user:pw@github.com/octo/hello",
    "https://github.com@evil.com/octo/hello", "https://github.com:443/octo/hello",
    "https://github.com:8080/octo/hello", "https://github.com/octo", "https://github.com/",
    "https://github.com/octo/hello/issues/1", "https://github.com/octo/hello/../x",
    "octo/hello/extra", "octo", "octo/..", "../hello", "-octo/hello", "octo-/hello",
    "octo/he llo", "octo/hel%2Flo", "https://github.com/octo%2Fx/hello",
    "https://github.com\\@evil.com/octo/hello", "//github.com/octo/hello",
    "github.com/octo/hello", "oc_to/hello", "octo/hel\nlo", "https://github.com/octo/hello\x00",
    "x" * 400,
]


@pytest.mark.parametrize("raw,expected", OK)
def test_parse_ok(raw, expected):
    assert pr.parse_github_url(raw) == expected


@pytest.mark.parametrize("raw", BAD)
def test_parse_rejects(raw):
    with pytest.raises(ValueError):
        pr.parse_github_url(raw)


REPOS = [
    {"id": 501, "full_name": "octo/hello", "default_branch": "trunk", "private": False},
    {"id": 502, "full_name": "octo/secret", "default_branch": "main", "private": True},
    {"id": 503, "full_name": "octo/two", "default_branch": "main", "private": False},
    {"id": 504, "full_name": "octo/three", "default_branch": "main", "private": False},
]


@pytest.fixture
def ws(db, make_user, client_for, delays):
    set_fake_github_data({"repos": REPOS})

    def _make(login):
        u = make_user(login)
        c = client_for(u)
        org_id = c.get("/me/workspace").json()["org_id"]
        return u, c, org_id

    return _make


def _post(c, org_id, url):
    return c.post(f"/orgs/{org_id}/repos/from-url", json={"url": url})


def test_from_url_creates_public_repo_and_job(db, ws, delays):
    u, c, org = ws("alice")
    r = _post(c, org, "https://github.com/octo/hello")
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["repo"]["source"] == "public_url" and body["repo"]["is_private"] is False
    assert body["repo"]["full_name"] == "octo/hello" and body["job"]["kind"] == "full"
    assert len(delays) == 1
    repo = db.scalar(select(Repository))
    assert repo.default_branch == "trunk" and repo.github_private is False
    assert repo.org_id.hex == org.replace("-", "")
    lst = c.get(f"/orgs/{org}/repos").json()
    assert [x["source"] for x in lst] == ["public_url"]


def test_invalid_url_422(ws):
    u, c, org = ws("alice")
    r = _post(c, org, "https://evil.com/octo/hello")
    assert r.status_code == 422 and r.json()["detail"] == pr.INVALID_URL


def test_private_and_missing_same_message(ws):
    u, c, org = ws("alice")
    a = _post(c, org, "octo/secret")
    b = _post(c, org, "octo/does-not-exist")
    assert a.status_code == b.status_code == 422
    msg = "Only public GitHub repositories can be added by link."
    assert a.json() == b.json() == {"detail": msg}


def test_duplicate_409(ws):
    u, c, org = ws("alice")
    assert _post(c, org, "octo/hello").status_code == 201
    assert _post(c, org, "octo/hello").status_code == 409


def test_per_user_cap(ws, monkeypatch):
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "max_public_repos_per_user", 2)
    u, c, org = ws("alice")
    assert _post(c, org, "octo/hello").status_code == 201
    assert _post(c, org, "octo/two").status_code == 201
    r = _post(c, org, "octo/three")
    assert r.status_code == 429


def test_rate_limit(ws, monkeypatch):
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "from_url_rate_limit", 2)
    u, c, org = ws("alice")
    assert _post(c, org, "octo/secret").status_code == 422
    assert _post(c, org, "octo/secret").status_code == 422
    assert _post(c, org, "octo/secret").status_code == 429


def test_cross_user_isolation(db, ws):
    ua, ca, oa = ws("alice")
    ub, cb, ob = ws("bob")
    assert _post(ca, oa, "octo/hello").status_code == 201
    assert _post(cb, ob, "octo/hello").status_code == 201
    rows = list(db.scalars(select(Repository)))
    assert len(rows) == 2 and rows[0].org_id != rows[1].org_id
    assert [x["full_name"] for x in ca.get(f"/orgs/{oa}/repos").json()] == ["octo/hello"]
    # bob cannot see or post into alice's workspace
    assert cb.get(f"/orgs/{oa}/repos").status_code == 403
    assert _post(cb, oa, "octo/two").status_code == 403
    # the cap counts only the caller's own repos
    assert pr.public_repo_count(db, ua.id) == 1 and pr.public_repo_count(db, ub.id) == 1


def test_from_url_needs_owner_and_auth(db, ws, client, make_user, client_for, add_member):
    from app.models import Organization

    u, c, org = ws("alice")
    assert client.post(f"/orgs/{org}/repos/from-url", json={"url": "octo/hello"}).status_code == 401
    member = make_user("mem")
    add_member(db.get(Organization, org), member)
    assert _post(client_for(member), org, "octo/hello").status_code == 403


def test_gateway_refuses_writes_on_public_url(db, ws):
    u, c, org = ws("alice")
    assert _post(c, org, "octo/hello").status_code == 201
    import uuid
    r = gateway.execute(
        db, uuid.UUID(org), "post_pr_comment", {"repo": "octo/hello", "number": 1, "body": "hi"}
    )
    assert r.status == "denied"
    rows = list(db.scalars(select(ToolCall)))
    assert rows and all(t.status == "denied" for t in rows)


def test_gateway_execute_approved_refuses_public_url(db, ws):
    """Even a forged approved write row is refused (defence in depth)."""
    import uuid

    from app.mcp import github_tools
    from app.models import Approval
    u, c, org = ws("alice")
    _post(c, org, "octo/hello")
    from app.models import Integration

    db.add(Integration(org_id=uuid.UUID(org), type="github", installation_id=424242))
    repo = db.scalar(select(Repository))
    args = {"repo": "octo/hello", "number": 1, "body": "hi"}
    tc = ToolCall(
        org_id=uuid.UUID(org), repository_id=repo.id, tool="post_pr_comment", args=args,
        risk="write", status="approved", idempotency_key="k1", args_sha256="x",
    )
    db.add(tc)
    db.flush()
    db.add(Approval(org_id=uuid.UUID(org), tool_call_id=tc.id, decided_by=u.id,
                    decision="approve", args_sha256="x"))
    db.commit()
    res = gateway.execute_approved(db, uuid.UUID(org), tc.id)
    assert res.status == "failed" and "added by link" in res.error
    assert github_tools.FAKE_WRITER_CALLS == []


def test_client_for_repo_picks_public_client_without_integration(db, ws):
    from app.services.github_app import FakeGitHubClient
    from app.services.repos import RepoError, client_for_repo

    u, c, org = ws("alice")
    assert _post(c, org, "octo/hello").status_code == 201
    repo = db.scalar(select(Repository))
    assert isinstance(client_for_repo(db, repo.org_id, repo), FakeGitHubClient)  # no Integration
    repo.source = "installation"  # an installation repo with no integration must still fail
    with pytest.raises(RepoError):
        client_for_repo(db, repo.org_id, repo)


def test_public_http_client_sends_no_installation_token():
    import httpx

    from app.services.github_app import HttpGitHubClient

    seen = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        return httpx.Response(200, json={"id": 1, "full_name": "o/n", "private": False})

    anon = HttpGitHubClient(0, transport=httpx.MockTransport(handler), public=True)
    assert anon.get_repo("o/n")["id"] == 1
    assert "authorization" not in seen[0].headers
    assert seen[0].url.path == "/repos/o/n"
    tok = HttpGitHubClient(0, token="pat123", transport=httpx.MockTransport(handler), public=True)
    tok.get_repo("o/n")
    assert seen[1].headers["authorization"] == "token pat123"


def test_viewer_blame_uses_public_client(db, ws):
    from app.services import viewer

    u, c, org = ws("alice")
    _post(c, org, "octo/hello")
    repo = db.scalar(select(Repository))
    set_fake_github_data({
        "repos": REPOS,
        "blame": {"octo/hello@" + "a" * 40 + ":x.py": [{"start_line": 1, "end_line": 1}]},
    })
    out = viewer.get_blame(db, repo.org_id, repo.id, "x.py", "a" * 40)
    assert out["ranges"] == [{"start_line": 1, "end_line": 1}]
