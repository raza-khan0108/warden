"""Real HTTP GitHub OAuth client, exercised against httpx.MockTransport (no network)."""
from urllib.parse import parse_qs, urlparse

import httpx
import pytest

from app.services import github_oauth
from app.services.github_oauth import HttpGitHubOAuthClient


@pytest.fixture
def mock_github(monkeypatch):
    """Route every httpx.Client the module creates through a recording MockTransport."""
    seen: list[httpx.Request] = []
    state = {"token_body": {"access_token": "gho_test"}, "user_status": 200}

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.host == "github.com" and request.url.path == "/login/oauth/access_token":
            return httpx.Response(200, json=state["token_body"])
        if request.url.host == "api.github.com" and request.url.path == "/user":
            if state["user_status"] != 200:
                return httpx.Response(state["user_status"], json={"message": "nope"})
            return httpx.Response(
                200,
                json={"id": 42, "login": "octo", "email": None, "avatar_url": "http://a/p.png"},
            )
        return httpx.Response(404)

    real_client = httpx.Client
    monkeypatch.setattr(
        github_oauth.httpx,
        "Client",
        lambda **kw: real_client(transport=httpx.MockTransport(handler), **kw),
    )
    return seen, state


def test_authorize_url_has_client_id_state_and_scope():
    url = HttpGitHubOAuthClient("cid", "csecret").authorize_url("st8")
    parsed = urlparse(url)
    q = parse_qs(parsed.query)
    assert (parsed.scheme, parsed.netloc, parsed.path) == (
        "https", "github.com", "/login/oauth/authorize"
    )
    assert q["client_id"] == ["cid"] and q["state"] == ["st8"]
    assert "csecret" not in url


def test_exchange_code_returns_user_and_sends_bearer(mock_github):
    seen, _ = mock_github
    user = HttpGitHubOAuthClient("cid", "csecret").exchange_code("abc")
    assert (user.id, user.login, user.email, user.avatar_url) == (
        42, "octo", None, "http://a/p.png"
    )
    token_req, user_req = seen
    body = parse_qs(token_req.content.decode())
    assert body == {"client_id": ["cid"], "client_secret": ["csecret"], "code": ["abc"]}
    assert user_req.headers["authorization"] == "Bearer gho_test"


def test_exchange_code_without_access_token_raises(mock_github):
    _, state = mock_github
    state["token_body"] = {"error": "bad_verification_code"}
    with pytest.raises(ValueError):
        HttpGitHubOAuthClient("cid", "csecret").exchange_code("bad")


def test_exchange_code_user_endpoint_error_propagates(mock_github):
    _, state = mock_github
    state["user_status"] = 401
    with pytest.raises(httpx.HTTPStatusError):
        HttpGitHubOAuthClient("cid", "csecret").exchange_code("abc")


def test_app_client_requires_private_key(monkeypatch):
    from app.config import get_settings
    from app.services.github_app import GitHubError, HttpGitHubAppClient

    monkeypatch.setattr(get_settings(), "github_app_private_key_path", "")
    with pytest.raises(GitHubError):
        HttpGitHubAppClient().get_installation(1)
