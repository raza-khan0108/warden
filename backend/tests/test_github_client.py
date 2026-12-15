"""GitHub App/installation client: JWT, token cache, pagination, redaction. No network (respx)."""
import httpx
import jwt
import pytest
import respx
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from app.config import get_settings
from app.services import github_app
from app.services.github_app import (
    FakeGitHubClient,
    GitHubError,
    HttpGitHubAppClient,
    HttpGitHubClient,
    clear_token_cache,
    make_app_jwt,
)

API = "https://api.github.com"
SECRET_TOKEN = "ghs_supersecrettoken123"


@pytest.fixture(scope="module")
def keypair():
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    priv = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    pub = key.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    return priv, pub


@pytest.fixture
def gh_env(tmp_path, monkeypatch, keypair):
    pem = tmp_path / "app.pem"
    pem.write_bytes(keypair[0])
    monkeypatch.setenv("GITHUB_APP_ID", "12345")
    monkeypatch.setenv("GITHUB_APP_PRIVATE_KEY_PATH", str(pem))
    get_settings.cache_clear()
    clear_token_cache()
    yield
    get_settings.cache_clear()
    clear_token_cache()


def _token_body(expires_at="2030-01-01T00:00:00Z"):
    return {"token": SECRET_TOKEN, "expires_at": expires_at}


def test_jwt_claims_and_signature(keypair):
    priv, pub = keypair
    token = make_app_jwt("12345", priv, now=1_000_000)
    opts = {"verify_exp": False, "verify_iat": False}
    claims = jwt.decode(token, pub, algorithms=["RS256"], options=opts)
    assert claims == {"iss": "12345", "iat": 1_000_000 - 60, "exp": 1_000_000 + 540}
    assert jwt.get_unverified_header(token)["alg"] == "RS256"


@respx.mock
def test_get_installation_uses_app_jwt(gh_env, keypair):
    route = respx.get(f"{API}/app/installations/77").mock(
        return_value=httpx.Response(200, json={"id": 77, "account": {"login": "octo-org"}})
    )
    info = HttpGitHubAppClient().get_installation(77)
    assert (info.id, info.account_login) == (77, "octo-org")
    auth = route.calls[0].request.headers["authorization"]
    assert auth.startswith("Bearer ")
    assert jwt.decode(auth[7:], keypair[1], algorithms=["RS256"])["iss"] == "12345"


@respx.mock
def test_installation_token_cached_until_near_expiry(gh_env):
    now = {"t": 1_900_000_000.0}  # expires_at below is 2030-01-01 = 1893456000 -> use own value
    exp = now["t"] + 3600
    from datetime import datetime, timezone

    iso = datetime.fromtimestamp(exp, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    tok = respx.post(f"{API}/app/installations/9/access_tokens").mock(
        return_value=httpx.Response(201, json=_token_body(iso))
    )
    respx.get(f"{API}/repos/o/r/commits/main").mock(
        return_value=httpx.Response(200, json={"sha": "abc"})
    )
    client = HttpGitHubClient(9, clock=lambda: now["t"])
    assert client.get_default_branch_sha("o/r", "main") == "abc"
    now["t"] += 3000  # still > 60s before expiry
    client.get_default_branch_sha("o/r", "main")
    assert tok.call_count == 1
    now["t"] = exp - 30  # inside the 60s skew window -> refresh
    client.get_default_branch_sha("o/r", "main")
    assert tok.call_count == 2
    sent = respx.calls.last.request.headers["authorization"]
    assert sent == f"token {SECRET_TOKEN}"


@respx.mock
def test_pagination_follows_link_header_and_excludes_prs(gh_env):
    respx.post(f"{API}/app/installations/9/access_tokens").mock(
        return_value=httpx.Response(201, json=_token_body())
    )
    page2 = f"{API}/repos/o/r/issues?page=2&per_page=100"
    respx.get(f"{API}/repos/o/r/issues", params={"page": "2"}).mock(
        return_value=httpx.Response(200, json=[{"number": 3}, {"number": 4, "pull_request": {}}])
    )
    respx.get(f"{API}/repos/o/r/issues").mock(
        return_value=httpx.Response(
            200,
            json=[{"number": 1}, {"number": 2, "pull_request": {}}],
            headers={"Link": f'<{page2}>; rel="next"'},
        )
    )
    issues = HttpGitHubClient(9).list_issues("o/r")
    assert [i["number"] for i in issues] == [1, 3]


@respx.mock
def test_compare_normalizes_status(gh_env):
    respx.post(f"{API}/app/installations/9/access_tokens").mock(
        return_value=httpx.Response(201, json=_token_body())
    )
    respx.get(f"{API}/repos/o/r/compare/a...b").mock(
        return_value=httpx.Response(
            200,
            json={
                "files": [
                    {"filename": "x.py", "status": "added"},
                    {"filename": "n.py", "status": "renamed", "previous_filename": "o.py"},
                    {"filename": "c.py", "status": "changed"},
                ]
            },
        )
    )
    files = HttpGitHubClient(9).compare("o/r", "a", "b")
    assert [(f["path"], f["status"]) for f in files] == [
        ("x.py", "added"),
        ("n.py", "renamed"),
        ("c.py", "modified"),
    ]
    assert files[1]["previous_path"] == "o.py"


@respx.mock
def test_error_does_not_leak_tokens(gh_env):
    respx.post(f"{API}/app/installations/9/access_tokens").mock(
        return_value=httpx.Response(201, json=_token_body())
    )
    respx.get(f"{API}/repos/o/r/commits/main").mock(
        return_value=httpx.Response(403, json={"message": "Resource not accessible"})
    )
    with pytest.raises(GitHubError) as ei:
        HttpGitHubClient(9).get_default_branch_sha("o/r", "main")
    msg = str(ei.value)
    assert "403" in msg and "/repos/o/r/commits/main" in msg
    assert SECRET_TOKEN not in msg and "Bearer" not in msg


@respx.mock
def test_token_exchange_failure_redacted(gh_env):
    respx.post(f"{API}/app/installations/9/access_tokens").mock(
        return_value=httpx.Response(401, json={"message": "Bad credentials"})
    )
    with pytest.raises(GitHubError) as ei:
        HttpGitHubClient(9).list_installation_repos()
    assert "eyJ" not in str(ei.value) and ei.value.status == 401


@respx.mock
def test_foreign_host_pagination_link_rejected(gh_env):
    respx.post(f"{API}/app/installations/9/access_tokens").mock(
        return_value=httpx.Response(201, json=_token_body())
    )
    respx.get(f"{API}/repos/o/r/issues/1/comments").mock(
        return_value=httpx.Response(
            200, json=[], headers={"Link": '<https://evil.example/x?page=2>; rel="next"'}
        )
    )
    with pytest.raises(GitHubError):
        HttpGitHubClient(9).list_issue_comments("o/r", 1)


def test_fake_client_in_memory_and_registry():
    data = {
        "branches": {"o/r": {"main": "s1"}},
        "issues": {"o/r": [{"number": 1}, {"number": 2, "pull_request": {}}]},
    }
    c = FakeGitHubClient(1, data)
    assert c.get_default_branch_sha("o/r", "main") == "s1"
    assert [i["number"] for i in c.list_issues("o/r")] == [1]
    github_app.set_fake_github_data({"repos": [{"full_name": "o/r"}]})
    try:
        assert github_app.get_github_client(1).list_installation_repos() == [{"full_name": "o/r"}]
    finally:
        github_app.set_fake_github_data(None)
