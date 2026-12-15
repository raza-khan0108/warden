"""Secret redaction: unit patterns plus end-to-end 'secret appears nowhere' checks."""
import json
import logging

import httpx
import pytest

from app.config import get_settings
from app.mcp import github_tools
from app.mcp import redact as R
from app.mcp.redact import REDACTED, redact, redact_exception, redact_text
from app.models import AgentRun, ToolCall
from tests.gw_support import dump_all, pend, run_agent, script_llm

GHP = "ghp_" + "A1b2C3d4" * 5
GHS = "ghs_" + "Z9y8X7w6" * 5
PAT = "github_pat_" + "11ABCDEFG0abcdefghij_" * 3
BEARER = "Bearer abcDEF123456.xyz-_~+/="
SK = "sk-" + "q" * 40
PEM = "-----BEGIN RSA PRIVATE KEY-----\nMIIEowIBAAKCAQEA\nzzzz\n-----END RSA PRIVATE KEY-----"
SETTINGS_SECRETS = {
    "secret_key": "sekret-key-value-123",
    "github_webhook_secret": "whsec-value-456789",
    "github_client_secret": "ghclientsecret-789012",
    "anthropic_api_key": "anthropic-key-abcdef01",
    "groq_api_key": "groq-key-abcdef0123",
    "gemini_api_key": "gemini-key-abcdef012",
    "voyage_api_key": "voyage-key-abcdef01",
    "langfuse_secret_key": "langfuse-secret-abcd",
}
LITERALS = [GHP, GHS, PAT, SK, "MIIEowIBAAKCAQEA", "abcDEF123456", *SETTINGS_SECRETS.values()]


@pytest.fixture
def secrets_configured(monkeypatch):
    s = get_settings()
    for k, v in SETTINGS_SECRETS.items():
        monkeypatch.setattr(s, k, v)
    return SETTINGS_SECRETS


def _body():
    return " | ".join([GHP, GHS, PAT, BEARER, SK, PEM, *SETTINGS_SECRETS.values()])


def assert_clean(blob: str, where: str):
    for lit in LITERALS:
        assert lit not in blob, f"{lit[:12]}... leaked into {where}"
    assert "BEGIN RSA PRIVATE KEY" not in blob, where


# ------------------------------------------------------------------------------ unit

@pytest.mark.parametrize("secret", [GHP, GHS, PAT, SK, BEARER, PEM,
                                    "gho_" + "a" * 30, "ghu_" + "a" * 30, "ghr_" + "a" * 30,
                                    "bearer lowercase-token-value"])
def test_patterns_scrubbed_in_text(secret):
    out = redact_text(f"before {secret} after")
    assert REDACTED in out and out.startswith("before ") and out.endswith(" after")
    assert secret not in out


def test_configured_secrets_scrubbed(secrets_configured):
    out = redact_text(" ".join(secrets_configured.values()))
    assert_clean(out, "text")
    assert out.count(REDACTED) == len(secrets_configured)


def test_short_or_empty_configured_values_are_ignored(monkeypatch):
    monkeypatch.setattr(get_settings(), "groq_api_key", "abc")
    monkeypatch.setattr(get_settings(), "voyage_api_key", "")
    assert redact_text("abc xyz") == "abc xyz"


def test_recursive_and_non_mutating():
    src = {"a": [GHP, {"b": (SK, 3, None, True)}], "n": 1.5, GHP: "keyed"}
    snap = json.dumps(src, sort_keys=True)
    out = redact(src)
    assert json.dumps(src, sort_keys=True) == snap
    assert GHP not in json.dumps(out) and SK not in json.dumps(out)
    assert out["n"] == 1.5 and out["a"][1]["b"][1:] == [3, None, True]


@pytest.mark.parametrize("key", ["token", "Authorization", "password", "api_key", "x-api-key",
                                 "client_secret", "private_key", "credentials"])
def test_secret_looking_keys_masked(key):
    assert redact({key: "plainvalue"}) == {key: REDACTED}


def test_non_secret_keys_and_non_strings_kept():
    assert redact({"number": 5, "repo": "a/b", "token": 5}) == {"number": 5, "repo": "a/b",
                                                               "token": 5}


def test_depth_bomb_is_bounded():
    v = "x"
    for _ in range(100):
        v = [v]
    assert REDACTED in json.dumps(redact(v))


def test_redact_exception_scrubs_and_caps():
    e = RuntimeError(f"boom {GHS} " + "y" * 5000)
    out = redact_exception(e, 200)
    assert out.startswith("RuntimeError: boom ") and len(out) <= 200 and GHS not in out


def test_jwt_slack_scrubbed():
    jwt_ = "eyJ" + "a" * 20 + "." + "b" * 20 + "." + "c" * 20
    assert jwt_ not in redact_text(jwt_)
    assert "xoxb-1234567890-abc" not in redact_text("xoxb-1234567890-abc")


def test_module_exports():
    assert R.REDACTED == "[REDACTED]"


# ------------------------------------------------------- 8. end-to-end: nowhere in storage

def test_write_flow_leaks_nothing_anywhere(gw, secrets_configured, caplog):
    caplog.set_level(logging.DEBUG)
    responses = []
    r = pend(gw.db, gw.org, args={"repo": "acme/app", "number": 2, "body": _body()})
    assert r.status == "pending_approval"
    c = gw.c(gw.owner)
    base = f"/orgs/{gw.org.id}/approvals"
    responses.append(c.get(base).text)
    responses.append(c.post(f"{base}/{r.tool_call_id}/approve").text)
    responses.append(c.post(f"{base}/{r.tool_call_id}/approve").text)
    responses.append(c.get(f"/orgs/{gw.org.id}/audit?limit=200").text)
    assert len(github_tools.FAKE_WRITER_CALLS) == 1
    sent = json.dumps(github_tools.FAKE_WRITER_CALLS)
    assert_clean(sent, "text sent to GitHub")
    assert_clean(caplog.text, "logs")
    assert_clean(dump_all(gw.db), "database (all tables)")
    for i, body in enumerate(responses):
        assert_clean(body, f"api response {i}")
    row = gw.db.scalars(__import__("sqlalchemy").select(ToolCall)).one()
    assert_clean(json.dumps([row.args, row.result, row.error]), "tool_calls")


def test_failed_write_error_text_is_scrubbed(gw, secrets_configured, caplog, monkeypatch):
    caplog.set_level(logging.DEBUG)

    def boom(*a, **k):
        raise RuntimeError(f"GitHub said no: {_body()}")

    monkeypatch.setattr(github_tools, "run_write", boom)
    r = pend(gw.db, gw.org)
    out = gw.c(gw.owner).post(f"/orgs/{gw.org.id}/approvals/{r.tool_call_id}/approve")
    assert out.json()["status"] == "failed"
    assert_clean(out.text, "response")
    assert_clean(dump_all(gw.db), "database")
    assert_clean(caplog.text, "logs")


def test_failed_read_error_text_is_scrubbed(gw, secrets_configured, monkeypatch):
    from app.mcp import gateway

    monkeypatch.setitem(github_tools.READ_HANDLERS, "get_issue",
                        lambda *a: (_ for _ in ()).throw(RuntimeError(_body())))
    r = gateway.execute(gw.db, gw.org.id, "get_issue", {"repo": "acme/app", "number": 1})
    assert r.status == "failed"
    assert_clean(r.error, "result error")
    assert_clean(dump_all(gw.db), "database")


def test_read_result_with_secrets_is_scrubbed_before_storage(gw, secrets_configured):
    from app.mcp import gateway
    from app.services.github_app import set_fake_github_data

    set_fake_github_data({"issues": {"acme/app": [
        {"number": 1, "title": GHP, "body": _body(), "state": "open"}]}})
    r = gateway.execute(gw.db, gw.org.id, "get_issue", {"repo": "acme/app", "number": 1})
    assert r.status == "completed"
    assert_clean(json.dumps(r.result), "returned result")
    assert_clean(dump_all(gw.db), "database")


def test_rejection_reason_is_scrubbed(gw, secrets_configured):
    r = pend(gw.db, gw.org)
    out = gw.c(gw.owner).post(f"/orgs/{gw.org.id}/approvals/{r.tool_call_id}/reject",
                              json={"reason": f"no, {_body()}"})
    assert out.status_code == 200
    assert_clean(out.text, "response")
    assert_clean(dump_all(gw.db), "database")


def test_denied_call_args_and_tool_name_scrubbed(gw, secrets_configured):
    from app.mcp import gateway

    gateway.execute(gw.db, gw.org.id, f"evil {GHP}", {"repo": "acme/app", "x": _body()})
    gateway.execute(gw.db, gw.org.id, "get_issue", {"repo": "acme/app", "number": 1,
                                                    "extra": _body()})
    assert_clean(dump_all(gw.db), "database")


def test_agent_flow_leaks_nothing(gw, secrets_configured, monkeypatch, caplog):
    caplog.set_level(logging.DEBUG)
    script_llm(monkeypatch,
               {"tool": "post_pr_comment",
                "args": {"repo": "acme/app", "number": 4, "body": _body()}},
               {"final": f"done {_body()}"})
    out = run_agent(gw, gw.owner, f"please comment {_body()}")
    tc = out["tool_calls"][0]["id"]
    resp = gw.c(gw.owner).post(f"/orgs/{gw.org.id}/approvals/{tc}/approve")
    run = gw.c(gw.owner).get(f"/orgs/{gw.org.id}/agent/runs/{out['id']}")
    for name, blob in [("agent response", json.dumps(out)), ("approve", resp.text),
                       ("run", run.text), ("logs", caplog.text), ("db", dump_all(gw.db))]:
        assert_clean(blob, name)
    gw.db.expire_all()
    ar = gw.db.get(AgentRun, out["id"])
    assert_clean(json.dumps([ar.input, ar.output, ar.state]), "agent_runs")


# ---------------------------------------------------- 11. token never stored (HTTP paths)

def test_minted_token_never_stored_or_logged(gw, caplog, monkeypatch):
    """A realistic token comes back from the (mock) token endpoint and is used for the POST."""
    from app.mcp import gateway, token_mint

    caplog.set_level(logging.DEBUG)
    token = "ghs_" + "T0k3n" * 8
    seen = []

    def mint_handler(request: httpx.Request):
        return httpx.Response(201, json={"token": token, "expires_at": "2099-01-01T00:00:00Z"})

    def api_handler(request: httpx.Request):
        seen.append(request.headers["authorization"])
        return httpx.Response(201, json={"id": 1, "html_url": "https://x/1", "number": 7})

    monkeypatch.setattr(token_mint, "_read_private_key", lambda: b"k")
    monkeypatch.setattr(token_mint, "make_app_jwt", lambda *a, **k: "app.jwt.value-" + "j" * 20)
    monkeypatch.setattr(
        gateway, "mint_installation_token",
        lambda inst, repo, perms: token_mint.mint_installation_token(
            inst, repo, perms, transport=httpx.MockTransport(mint_handler)))
    monkeypatch.setattr(github_tools, "get_github_writer",
                        lambda: github_tools.HttpGitHubWriter(httpx.MockTransport(api_handler)))
    r = pend(gw.db, gw.org)
    out = gw.c(gw.owner).post(f"/orgs/{gw.org.id}/approvals/{r.tool_call_id}/approve")
    assert out.json()["status"] == "executed", out.text
    assert seen == [f"token {token}"]  # it WAS used on the wire
    for name, blob in [("response", out.text), ("logs", caplog.text), ("db", dump_all(gw.db))]:
        assert token not in blob and "app.jwt.value" not in blob, name
