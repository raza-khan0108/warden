"""B6: gateway READ tools use a repo + permission scoped token (short cache); writes never cache."""
import json
import logging

import httpx
import pytest
from sqlalchemy import select

from app.mcp import gateway, github_tools, redact, token_mint
from app.models import AuditLog, ToolCall
from app.services import github_app
from tests.gw_support import dump_all


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    token_mint.clear_read_token_cache()
    redact.clear_registered_secrets()
    monkeypatch.setattr(token_mint, "_read_private_key", lambda: b"k")
    monkeypatch.setattr(token_mint, "make_app_jwt", lambda *a, **k: "APPJWT")
    yield
    token_mint.clear_read_token_cache()
    redact.clear_registered_secrets()


class Mint:
    def __init__(self):
        self.reqs = []
        self.n = 0

    def transport(self):
        def h(req):
            self.reqs.append(req)
            self.n += 1
            return httpx.Response(201, json={"token": f"ghs_tok{self.n:02d}" + "x" * 30,
                                             "expires_at": "2099-01-01T00:00:00Z"})
        return httpx.MockTransport(h)

    def body(self, i=-1):
        return json.loads(self.reqs[i].content)


class Clock:
    t = 1000.0

    def __call__(self):
        return self.t


def _read(m, clock, inst=7, repo="acme/app", perms=None):
    return token_mint.mint_read_token(inst, repo, perms or {"issues": "read"},
                                      transport=m.transport(), clock=clock)


def test_read_mint_scopes_to_repo_and_tool_permissions():
    m, c = Mint(), Clock()
    _read(m, c, perms={"pull_requests": "read"})
    assert m.body() == {"repositories": ["app"], "permissions": {"pull_requests": "read"}}
    assert m.reqs[0].url.path == "/app/installations/7/access_tokens"


def test_cache_hit_within_ttl_and_miss_after():
    m, c = Mint(), Clock()
    a = _read(m, c)
    c.t += 59
    assert _read(m, c) == a and m.n == 1
    c.t += 2  # 61 s: past the 60 s default TTL
    b = _read(m, c)
    assert b != a and m.n == 2


def test_never_shared_across_permissions_repos_or_installations():
    m, c = Mint(), Clock()
    toks = {
        _read(m, c, perms={"issues": "read"}),
        _read(m, c, perms={"pull_requests": "read"}),
        _read(m, c, perms={"issues": "read", "contents": "read"}),
        _read(m, c, repo="acme/other"),
        _read(m, c, inst=8),
    }
    assert len(toks) == 5 and m.n == 5
    # key is order-insensitive for the same permission set
    one = _read(m, c, perms={"issues": "read", "contents": "read"})
    two = _read(m, c, perms={"contents": "read", "issues": "read"})
    assert one == two


def test_write_tokens_are_never_cached_and_never_use_the_read_cache():
    m = Mint()
    perms = {"issues": "write"}
    a = token_mint.mint_installation_token(7, "acme/app", perms, transport=m.transport())
    b = token_mint.mint_installation_token(7, "acme/app", perms, transport=m.transport())
    assert a != b and m.n == 2
    assert token_mint._read_cache == {}
    c = Clock()
    r1 = _read(m, c, perms=perms)
    assert r1 not in (a, b)


def test_ttl_setting_zero_disables_cache(monkeypatch):
    from app.config import get_settings
    monkeypatch.setattr(get_settings(), "read_token_ttl_seconds", 0)
    m, c = Mint(), Clock()
    assert _read(m, c) != _read(m, c)


def test_minted_token_is_registered_for_redaction():
    m, c = Mint(), Clock()
    t = _read(m, c)
    assert redact.redact_text(f"x {t} y") == f"x {redact.REDACTED} y"


def test_http_client_uses_scoped_token_not_installation_token():
    seen = []

    def h(req):
        seen.append(req)
        return httpx.Response(200, json={"number": 1})

    github_app.clear_token_cache()
    cl = github_app.HttpGitHubClient(7, transport=httpx.MockTransport(h), token="SCOPED-TOKEN-123")
    cl.get_issue("acme/app", 1)
    assert [r.url.path for r in seen] == ["/repos/acme/app/issues/1"]  # no installation mint
    assert seen[0].headers["authorization"] == "token SCOPED-TOKEN-123"


def test_gateway_read_path_mints_scoped_token_and_hands_it_to_the_client(gw, monkeypatch):
    calls = []
    monkeypatch.setattr(gateway, "mint_read_token",
                        lambda i, r, p: calls.append((i, r, dict(p))) or "SCOPED-ABC-123456")
    real = github_tools.get_github_client
    clients = []
    monkeypatch.setattr(github_tools, "get_github_client",
                        lambda inst, scoped_token=None: clients.append(scoped_token) or real(inst))
    r = gateway.execute(gw.db, gw.org.id, "get_issue", {"repo": "acme/app", "number": 1})
    assert r.status == "completed"
    assert calls == [(gw.db.scalar(select(__import__("app.models", fromlist=["Integration"])
                                    .Integration.installation_id)), "acme/app",
                      {"issues": "read"})]
    assert clients == ["SCOPED-ABC-123456"]


def test_search_chunks_needs_no_token(gw, monkeypatch):
    monkeypatch.setattr(gateway, "mint_read_token",
                        lambda *a: pytest.fail("search_chunks must not mint a token"))
    r = gateway.execute(gw.db, gw.org.id, "search_chunks", {"repo": "acme/app", "query": "x"})
    assert r.status == "completed"


def test_fake_path_stays_offline(gw):
    # env=test + flag: mint_read_token returns the fake token with no transport at all
    assert token_mint.mint_read_token(1, "acme/app", {"issues": "read"}) == token_mint.FAKE_TOKEN
    assert token_mint._read_cache == {}


def test_token_never_in_rows_audit_or_logs(gw, monkeypatch, caplog):
    redact.install_log_redaction()
    tok = "ghs_" + "R3adT0k3n" * 4
    monkeypatch.setattr(gateway, "mint_read_token",
                        lambda *a: (redact.register_secret(tok, 60), tok)[1])
    seen = []
    real = github_tools.get_github_client

    def spy(inst, scoped_token=None):
        seen.append(scoped_token)
        logging.getLogger("t").warning("using %s", scoped_token)
        return real(inst)

    monkeypatch.setattr(github_tools, "get_github_client", spy)
    with caplog.at_level(logging.DEBUG):
        r = gateway.execute(gw.db, gw.org.id, "get_issue", {"repo": "acme/app", "number": 1})
    assert r.status == "completed" and seen == [tok]
    blob = dump_all(gw.db)
    assert tok not in blob and tok not in caplog.text
    assert gw.db.scalar(select(ToolCall).where(ToolCall.tool == "get_issue")) is not None
    assert gw.db.scalars(select(AuditLog)).first() is not None
