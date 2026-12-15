"""Gateway handlers: arg validation before any handler, read/write handlers, HTTP paths."""
import json

import httpx
import pytest
from sqlalchemy import func, select

from app.mcp import gateway, github_tools, registry, token_mint
from app.models import Approval, ToolCall
from app.services import github_app
from app.services.github_app import GitHubError, set_fake_github_data
from tests.gw_support import actions, dump_all, pend
from tests.test_search import add_chunk


@pytest.fixture
def spies(monkeypatch):
    """Replace every read handler, the writer entry point and the token mint with spies."""
    calls = []
    for name in list(github_tools.READ_HANDLERS):
        monkeypatch.setitem(github_tools.READ_HANDLERS, name,
                            lambda *a, _n=name: calls.append(("read", _n)))
    monkeypatch.setattr(github_tools, "run_write", lambda *a, **k: calls.append(("write",)))
    monkeypatch.setattr(gateway, "mint_installation_token", lambda *a, **k: calls.append(("mint",)))
    monkeypatch.setattr(github_app, "get_github_client",
                        lambda *a: calls.append(("client",)))
    monkeypatch.setattr(github_tools, "get_github_client", lambda *a: calls.append(("client",)))
    return calls


def n_rows(db):
    return db.scalar(select(func.count()).select_from(ToolCall))


R = "acme/app"
BAD_ARGS = [
    # extra keys
    ("get_issue", {"repo": R, "number": 1, "extra": 1}),
    ("post_pr_comment", {"repo": R, "number": 1, "body": "x", "org_id": "abc"}),
    ("create_issue", {"repo": R, "title": "t", "body": "", "installation_id": 5}),
    ("search_chunks", {"repo": R, "query": "q", "approved": True}),
    # missing required
    ("get_issue", {"repo": R}),
    ("get_issue", {"number": 1}),
    ("post_pr_comment", {"repo": R, "number": 1}),
    ("create_issue", {"repo": R, "title": "t"}),
    ("get_file_at_sha", {"repo": R, "path": "a"}),
    ("get_issue", {}),
    # wrong types
    ("get_issue", {"repo": R, "number": "1"}),
    ("get_issue", {"repo": R, "number": 1.5}),
    ("get_issue", {"repo": R, "number": True}),
    ("get_issue", {"repo": R, "number": 0}),
    ("get_issue", {"repo": R, "number": -3}),
    ("get_issue", {"repo": R, "number": 10**9}),
    ("get_issue", {"repo": 5, "number": 1}),
    ("get_issue", {"repo": None, "number": 1}),
    ("post_pr_comment", {"repo": R, "number": 1, "body": 5}),
    ("post_pr_comment", {"repo": R, "number": 1, "body": ["x"]}),
    ("create_issue", {"repo": R, "title": "t", "body": "b", "labels": "bug"}),
    ("create_issue", {"repo": R, "title": "t", "body": "b", "labels": [1]}),
    ("search_chunks", {"repo": R, "query": "q", "k": "5"}),
    ("search_chunks", {"repo": R, "query": "q", "k": 11}),
    ("search_chunks", {"repo": R, "query": "q", "k": 0}),
    ("search_chunks", {"repo": R, "query": ""}),
    # over-length
    ("post_pr_comment", {"repo": R, "number": 1, "body": "x" * 8001}),
    ("post_pr_comment", {"repo": R, "number": 1, "body": ""}),
    ("create_issue", {"repo": R, "title": "t" * 257, "body": ""}),
    ("create_issue", {"repo": R, "title": "t", "body": "b" * 8001}),
    ("create_issue", {"repo": R, "title": "t", "body": "", "labels": list("abcdef")}),
    ("create_issue", {"repo": R, "title": "t", "body": "", "labels": ["x" * 51]}),
    ("search_chunks", {"repo": R, "query": "q" * 501}),
    # bad repo shape
    ("get_issue", {"repo": "no-slash", "number": 1}),
    ("get_issue", {"repo": "a/b/c", "number": 1}),
    ("get_issue", {"repo": "../etc/passwd", "number": 1}),
    ("get_issue", {"repo": "acme/app?x=1", "number": 1}),
    ("get_issue", {"repo": "a" * 150 + "/app", "number": 1}),
    # path traversal / bad sha in get_file_at_sha
    ("get_file_at_sha", {"repo": R, "path": "../../etc/passwd", "sha": "abc1234"}),
    ("get_file_at_sha", {"repo": R, "path": "a/../../b", "sha": "abc1234"}),
    ("get_file_at_sha", {"repo": R, "path": "a/..", "sha": "abc1234"}),
    ("get_file_at_sha", {"repo": R, "path": "..", "sha": "abc1234"}),
    ("get_file_at_sha", {"repo": R, "path": "/etc/passwd", "sha": "abc1234"}),
    ("get_file_at_sha", {"repo": R, "path": "", "sha": "abc1234"}),
    ("get_file_at_sha", {"repo": R, "path": "x" * 501, "sha": "abc1234"}),
    ("get_file_at_sha", {"repo": R, "path": "README.md", "sha": "main"}),
    ("get_file_at_sha", {"repo": R, "path": "README.md", "sha": "abc12"}),
    ("get_file_at_sha", {"repo": R, "path": "README.md", "sha": "abc1234/../x"}),
    ("get_file_at_sha", {"repo": R, "path": "README.md", "sha": "g" * 40}),
    ("get_file_at_sha", {"repo": R, "path": "README.md", "sha": "a" * 41}),
    # not an object
    ("get_issue", None),
    ("get_issue", []),
    ("get_issue", "repo=acme/app"),
    ("get_issue", 5),
    ("post_pr_comment", [R, 1, "x"]),
]


@pytest.mark.parametrize("tool,args", BAD_ARGS, ids=[f"{i}-{t}" for i, (t, _) in
                                                      enumerate(BAD_ARGS)])
def test_invalid_args_rejected_before_any_handler(gw, spies, tool, args):
    r = gateway.execute(gw.db, gw.org.id, tool, args)
    assert r.status == "denied" and r.error.startswith("invalid arguments")
    assert spies == []  # no handler, no GitHub client, no token mint, no writer
    assert github_tools.FAKE_WRITER_CALLS == []
    row = gw.db.get(ToolCall, r.tool_call_id)
    assert row.status == "denied" and row.repository_id is None and row.result is None
    assert gw.db.scalar(select(func.count()).select_from(Approval)) == 0
    assert "tool.denied" in actions(gw.db, gw.org)


def test_nul_byte_in_args_is_denied_not_raised(gw, spies):
    """Postgres jsonb cannot store NUL: the denied row must still be written, not raise."""
    r = gateway.execute(gw.db, gw.org.id, "get_file_at_sha",
                        {"repo": R, "path": "a\x00b", "sha": "abc1234"})
    assert r.status == "denied"
    assert spies == []


def test_valid_paths_with_dots_are_accepted(gw):
    set_fake_github_data({"files": {f"{R}@abc1234:.github/a..b/x.tar.gz": "ok",
                                    f"{R}@abc1234:src/a/b.py": "py"}})
    for p, want in ((".github/a..b/x.tar.gz", "ok"), ("src/a/b.py", "py")):
        r = gateway.execute(gw.db, gw.org.id, "get_file_at_sha",
                            {"repo": R, "path": p, "sha": "abc1234"})
        assert r.status == "completed" and r.result["content"] == want


def test_valid_write_args_do_not_call_writer_at_request_time(gw, spies):
    r = pend(gw.db, gw.org)
    assert r.status == "pending_approval" and spies == []


def test_idempotency_key_reuse_with_different_args_denied(gw):
    a = pend(gw.db, gw.org, idempotency_key="k")
    b = pend(gw.db, gw.org, args={"repo": R, "number": 9, "body": "different"},
             idempotency_key="k")
    assert a.status == "pending_approval" and b.status == "denied"
    assert n_rows(gw.db) == 1


# ------------------------------------------------------------- 9. read handlers

def test_search_chunks_is_org_and_repo_scoped_and_caps_k(gw):
    for i in range(12):
        add_chunk(gw.db, gw.org, gw.repo, f"src/f{i}.py", f"def widget_{i}(): return 'widget'")
    add_chunk(gw.db, gw.org_b, gw.repo_b, "secret.py", "def widget_secret(): return 'widget'")
    r = gateway.execute(gw.db, gw.org.id, "search_chunks", {"repo": R, "query": "widget", "k": 3})
    assert r.status == "completed"
    hits = r.result["hits"]
    assert len(hits) == 3
    assert all(h["path"].startswith("src/") for h in hits)
    assert "secret.py" not in json.dumps(r.result)
    assert set(hits[0]) == {"path", "sha", "start_line", "end_line", "symbol", "text"}
    # k above the cap is refused by the schema, default k applies when omitted
    assert gateway.execute(gw.db, gw.org.id, "search_chunks",
                           {"repo": R, "query": "widget", "k": 11}).status == "denied"
    dflt = gateway.execute(gw.db, gw.org.id, "search_chunks", {"repo": R, "query": "widget"})
    assert len(dflt.result["hits"]) == 5
    mx = gateway.execute(gw.db, gw.org.id, "search_chunks",
                         {"repo": R, "query": "widget", "k": 10})
    assert len(mx.result["hits"]) == 10


def test_search_chunks_cannot_reach_other_orgs_repo_by_name(gw):
    add_chunk(gw.db, gw.org_b, gw.repo_b, "secret.py", "def widget_secret(): return 'widget'")
    r = gateway.execute(gw.db, gw.org.id, "search_chunks",
                        {"repo": "other/secret", "query": "widget"})
    assert r.status == "denied"
    # org B's own call works and is scoped to org B
    ok = gateway.execute(gw.db, gw.org_b.id, "search_chunks",
                         {"repo": "other/secret", "query": "widget"})
    assert ok.status == "completed" and len(ok.result["hits"]) == 1


def test_search_chunks_path_prefix_and_text_cap(gw):
    add_chunk(gw.db, gw.org, gw.repo, "a/x.py", "widget " + "z" * 6000)
    add_chunk(gw.db, gw.org, gw.repo, "b/y.py", "widget")
    r = gateway.execute(gw.db, gw.org.id, "search_chunks",
                        {"repo": R, "query": "widget", "path_prefix": "a/"})
    assert [h["path"] for h in r.result["hits"]] == ["a/x.py"]
    assert len(r.result["hits"][0]["text"]) == 4000


def test_search_chunks_no_hits_is_empty_not_error(gw):
    r = gateway.execute(gw.db, gw.org.id, "search_chunks", {"repo": R, "query": "nothing"})
    assert r.status == "completed" and r.result == {"hits": []}


def test_list_issues_handler(gw):
    set_fake_github_data({"issues": {R: [
        {"number": 1, "title": "a", "body": "b" * 70_000, "state": "open", "user": {"login": "u"},
         "secret_field": "dropped"},
        {"number": 2, "title": "pr", "pull_request": {}},
        {"number": 3, "title": "c", "state": "closed", "updated_at": "2030-01-01"},
    ]}})
    r = gateway.execute(gw.db, gw.org.id, "list_issues", {"repo": R})
    assert r.status == "completed" and r.result["total"] == 2
    first = r.result["issues"][0]
    assert first["user"] == "u" and "secret_field" not in first
    assert len(first["body"]) == github_tools.MAX_TEXT
    since = gateway.execute(gw.db, gw.org.id, "list_issues", {"repo": R, "since": "2029-01-01"})
    assert [i["number"] for i in since.result["issues"]] == [3]


def test_list_issues_caps_items(gw):
    set_fake_github_data({"issues": {R: [{"number": i, "title": "t"} for i in range(1, 80)]}})
    r = gateway.execute(gw.db, gw.org.id, "list_issues", {"repo": R})
    assert len(r.result["issues"]) == github_tools.MAX_ITEMS and r.result["total"] == 79


def test_get_issue_and_pull_not_found_is_failed_row(gw):
    for tool in ("get_issue", "get_pull"):
        r = gateway.execute(gw.db, gw.org.id, tool, {"repo": R, "number": 999})
        assert r.status == "failed" and "404" in r.error
        assert gw.db.get(ToolCall, r.tool_call_id).status == "failed"
    assert "tool.failed" in actions(gw.db, gw.org)


def test_get_pull_and_diff_and_list_pulls(gw):
    p = gateway.execute(gw.db, gw.org.id, "get_pull", {"repo": R, "number": 2})
    assert p.result["pull"]["title"] == "pr"
    d = gateway.execute(gw.db, gw.org.id, "get_pr_diff", {"repo": R, "number": 2})
    assert d.result == {"number": 2, "diff": "diff --git a b", "truncated": False}
    lp = gateway.execute(gw.db, gw.org.id, "list_pulls", {"repo": R})
    assert lp.result["total"] == 1


def test_diff_truncation_flag(gw):
    set_fake_github_data({"diffs": {f"{R}#2": "d" * (github_tools.MAX_TEXT + 5)}})
    d = gateway.execute(gw.db, gw.org.id, "get_pr_diff", {"repo": R, "number": 2})
    assert d.result["truncated"] is True and len(d.result["diff"]) == github_tools.MAX_TEXT


def test_read_handlers_receive_db_derived_context_not_model_values(gw, monkeypatch):
    seen = {}

    def spy(ctx, a):
        seen["ctx"], seen["a"] = ctx, a
        return {}

    monkeypatch.setitem(github_tools.READ_HANDLERS, "get_issue", spy)
    gateway.execute(gw.db, gw.org.id, "get_issue", {"repo": R, "number": 1})
    ctx = seen["ctx"]
    assert ctx.org_id == gw.org.id and ctx.repo_id == gw.repo.id and ctx.repo_full_name == R
    assert ctx.installation_id == gw.db.scalar(
        select(__import__("app.models", fromlist=["Integration"]).Integration.installation_id)
        .where(__import__("app.models", fromlist=["Integration"]).Integration.org_id == gw.org.id))


# --------------------------------------------- 9. create_issue / post_pr_comment full flow

def test_create_issue_full_approve_and_execute_records_exact_args(gw):
    args = {"repo": R, "title": "Crash on start", "body": "steps...", "labels": ["bug", "p1"]}
    r = pend(gw.db, gw.org, "create_issue", args)
    assert r.status == "pending_approval" and github_tools.FAKE_WRITER_CALLS == []
    out = gw.c(gw.owner).post(f"/orgs/{gw.org.id}/approvals/{r.tool_call_id}/approve")
    assert out.status_code == 200 and out.json()["status"] == "executed"
    assert github_tools.FAKE_WRITER_CALLS == [
        {"op": "create_issue", "repo": R, "title": "Crash on start", "body": "steps...",
         "labels": ["bug", "p1"], "has_token": True}]
    row = gw.db.get(ToolCall, r.tool_call_id, populate_existing=True)
    assert row.args == args and row.result["html_url"] and row.executed_at
    assert actions(gw.db, gw.org) == ["tool.requested", "tool.pending_approval",
                                      "approval.approved", "tool.executing", "tool.executed"]


def test_create_issue_without_labels_defaults_to_empty(gw):
    r = pend(gw.db, gw.org, "create_issue", {"repo": R, "title": "t", "body": ""})
    gw.c(gw.owner).post(f"/orgs/{gw.org.id}/approvals/{r.tool_call_id}/approve")
    assert github_tools.FAKE_WRITER_CALLS[0]["labels"] == []


def test_post_pr_comment_executes_exact_args_once(gw):
    r = pend(gw.db, gw.org, args={"repo": R, "number": 42, "body": "LGTM\nwith newline"})
    c = gw.c(gw.owner)
    for _ in range(3):
        c.post(f"/orgs/{gw.org.id}/approvals/{r.tool_call_id}/approve")
    assert github_tools.FAKE_WRITER_CALLS == [
        {"op": "post_pr_comment", "repo": R, "number": 42, "body": "LGTM\nwith newline",
         "has_token": True}]


def test_write_uses_db_repo_name_not_model_value(gw, monkeypatch):
    r = pend(gw.db, gw.org)
    gw.db.execute(__import__("sqlalchemy").update(ToolCall).where(ToolCall.id == r.tool_call_id)
                  .values(args={"repo": "other/secret", "number": 2, "body": "tampered"}))
    gw.db.commit()
    out = gw.c(gw.owner).post(f"/orgs/{gw.org.id}/approvals/{r.tool_call_id}/approve")
    assert out.json()["status"] == "failed"  # stored repo != approved repo row
    assert github_tools.FAKE_WRITER_CALLS == []


def test_tool_unregistered_or_args_tampered_after_approval_fails_closed(gw):
    r = pend(gw.db, gw.org)
    gw.db.execute(__import__("sqlalchemy").update(ToolCall).where(ToolCall.id == r.tool_call_id)
                  .values(args={"repo": R, "number": 2, "body": "x" * 9000}))
    gw.db.commit()
    out = gw.c(gw.owner).post(f"/orgs/{gw.org.id}/approvals/{r.tool_call_id}/approve")
    assert out.json()["status"] == "failed" and github_tools.FAKE_WRITER_CALLS == []


# ----------------------------------------------- 11. real HTTP paths via MockTransport

def make_transport(routes, seen):
    def handler(request: httpx.Request):
        seen.append(request)
        for (method, path), resp in routes.items():
            if request.method == method and request.url.path == path:
                return resp(request) if callable(resp) else resp
        return httpx.Response(404, json={"message": "no route"})

    return httpx.MockTransport(handler)


@pytest.fixture
def real_env(monkeypatch):
    """Exercise the real token mint code path (env is 'test' so we pass a transport)."""
    monkeypatch.setattr(token_mint, "_read_private_key", lambda: b"unused")
    monkeypatch.setattr(token_mint, "make_app_jwt", lambda *a, **k: "APPJWT")


@pytest.mark.parametrize("tool,perms", [
    ("post_pr_comment", {"pull_requests": "write"}),
    ("create_issue", {"issues": "write"}),
    ("get_issue", {"issues": "read"}),
    ("list_issues", {"issues": "read"}),
    ("get_pull", {"pull_requests": "read"}),
    ("list_pulls", {"pull_requests": "read"}),
    ("get_pr_diff", {"pull_requests": "read"}),
    ("get_file_at_sha", {"contents": "read"}),
    ("search_chunks", {}),
])
def test_registry_declares_minimum_permissions(tool, perms):
    assert registry.get(tool).permissions == perms


@pytest.mark.parametrize("tool", ["post_pr_comment", "create_issue"])
def test_token_mint_requests_only_that_repo_and_minimum_permissions(real_env, tool):
    seen = []
    t = make_transport({("POST", "/app/installations/77/access_tokens"): httpx.Response(
        201, json={"token": "ghs_" + "m" * 36, "expires_at": "2099-01-01T00:00:00Z"})}, seen)
    perms = registry.get(tool).permissions
    tok = token_mint.mint_installation_token(77, "acme/app", perms, transport=t)
    assert tok == "ghs_" + "m" * 36
    (req,) = seen
    assert req.method == "POST" and req.url.path == "/app/installations/77/access_tokens"
    body = json.loads(req.content)
    assert body == {"repositories": ["app"], "permissions": perms}  # name only, nothing broader
    assert req.headers["authorization"] == "Bearer APPJWT"
    assert len(body["permissions"]) == 1 and list(body["permissions"].values()) == ["write"]


def test_token_mint_error_paths(real_env):
    seen = []
    for resp, frag in [
        (httpx.Response(403, json={"message": "Resource not accessible"}), "403"),
        (httpx.Response(201, json={"nope": 1}), "invalid token response"),
        (httpx.Response(201, content=b"not json"), "invalid token response"),
    ]:
        t = make_transport({("POST", "/app/installations/1/access_tokens"): resp}, seen)
        with pytest.raises(GitHubError) as e:
            token_mint.mint_installation_token(1, "a/b", {"issues": "write"}, transport=t)
        assert frag in str(e.value)

    def boom(request):
        raise httpx.ConnectError("conn refused " + "ghs_" + "x" * 30)

    with pytest.raises(GitHubError) as e:
        token_mint.mint_installation_token(1, "a/b", {}, transport=httpx.MockTransport(boom))
    assert "ghs_" not in str(e.value)  # transport error text is dropped, only the type kept


def test_token_mint_test_env_returns_fake_without_network():
    assert token_mint.mint_installation_token(1, "a/b", {"issues": "write"}) == \
        token_mint.FAKE_TOKEN


def test_http_writer_post_pr_comment_exact_request():
    seen = []
    t = make_transport({("POST", "/repos/acme/app/issues/42/comments"): httpx.Response(
        201, json={"id": 9, "html_url": "https://github.com/acme/app/pull/42#c9",
                   "body": "echo", "user": {"login": "bot"}})}, seen)
    out = github_tools.HttpGitHubWriter(t).post_pr_comment("TOK123", "acme/app", 42, "hello")
    (req,) = seen
    assert req.method == "POST" and req.url.path == "/repos/acme/app/issues/42/comments"
    assert json.loads(req.content) == {"body": "hello"}
    assert req.headers["authorization"] == "token TOK123"
    assert req.headers["accept"] == "application/vnd.github+json"
    assert str(req.url).startswith("https://api.github.com/")
    assert out == {"id": 9, "number": None, "html_url": "https://github.com/acme/app/pull/42#c9"}


def test_http_writer_create_issue_exact_request():
    seen = []
    t = make_transport({("POST", "/repos/acme/app/issues"): httpx.Response(
        201, json={"id": 5, "number": 12, "html_url": "https://github.com/acme/app/issues/12"})},
        seen)
    w = github_tools.HttpGitHubWriter(t)
    out = w.create_issue("TOK", "acme/app", "T", "B", ["bug"])
    assert json.loads(seen[0].content) == {"title": "T", "body": "B", "labels": ["bug"]}
    assert out["number"] == 12
    w.create_issue("TOK", "acme/app", "T", "B", [])
    assert json.loads(seen[1].content) == {"title": "T", "body": "B"}  # no empty labels key


def test_http_writer_failure_modes():
    seen = []
    t = make_transport({("POST", "/repos/a/b/issues/1/comments"): httpx.Response(
        422, json={"message": "Validation Failed"})}, seen)
    with pytest.raises(GitHubError) as e:
        github_tools.HttpGitHubWriter(t).post_pr_comment("T", "a/b", 1, "x")
    assert "422" in str(e.value) and "Validation Failed" in str(e.value)
    t2 = make_transport({("POST", "/repos/a/b/issues/1/comments"): httpx.Response(
        201, content=b"<html>")}, seen)
    with pytest.raises(GitHubError):
        github_tools.HttpGitHubWriter(t2).post_pr_comment("T", "a/b", 1, "x")


def test_http_writer_number_cannot_inject_path():
    seen = []
    t = make_transport({}, seen)
    with pytest.raises((GitHubError, ValueError)):
        github_tools.HttpGitHubWriter(t).post_pr_comment("T", "a/b", "1/../../x", "x")  # type: ignore[arg-type]
    assert seen == []


def _wire_real_http(monkeypatch, mint_resp, api_resp, seen):
    routes = {("POST", "/app/installations/%d/access_tokens"): mint_resp}
    mint_t = httpx.MockTransport(lambda r: (seen.append(("mint", r)), mint_resp)[1])
    api_t = httpx.MockTransport(lambda r: (seen.append(("api", r)), api_resp)[1])
    del routes
    monkeypatch.setattr(token_mint, "_read_private_key", lambda: b"k")
    monkeypatch.setattr(token_mint, "make_app_jwt", lambda *a, **k: "APPJWT")
    monkeypatch.setattr(
        gateway, "mint_installation_token",
        lambda i, r, p: token_mint.mint_installation_token(i, r, p, transport=mint_t))
    monkeypatch.setattr(github_tools, "get_github_writer",
                        lambda: github_tools.HttpGitHubWriter(api_t))


def test_full_http_flow_mints_scoped_token_then_posts_and_stores_no_token(gw, monkeypatch):
    seen = []
    token = "ghs_" + "S3cr3t" * 6
    _wire_real_http(
        monkeypatch,
        httpx.Response(201, json={"token": token, "expires_at": "2099-01-01T00:00:00Z"}),
        httpx.Response(201, json={"id": 3, "html_url": "https://github.com/acme/app/pull/2#c"}),
        seen)
    r = pend(gw.db, gw.org)
    assert seen == []  # nothing on the wire while pending
    out = gw.c(gw.owner).post(f"/orgs/{gw.org.id}/approvals/{r.tool_call_id}/approve")
    assert out.json()["status"] == "executed"
    kinds = [k for k, _ in seen]
    assert kinds == ["mint", "api"]
    mint_req, api_req = seen[0][1], seen[1][1]
    inst = gw.db.scalar(select(__import__("app.models", fromlist=["Integration"]).Integration
                               .installation_id))
    assert mint_req.url.path == f"/app/installations/{inst}/access_tokens"
    assert json.loads(mint_req.content) == {"repositories": ["app"],
                                            "permissions": {"pull_requests": "write"}}
    assert api_req.headers["authorization"] == f"token {token}"
    assert api_req.url.path == "/repos/acme/app/issues/2/comments"
    assert json.loads(api_req.content) == {"body": "hi"}
    assert token not in dump_all(gw.db) and token not in out.text


@pytest.mark.parametrize("leak", [
    "ghs_" + "L" * 36,
    "github_pat_" + "Q" * 30,
    "Bearer " + "B" * 30,
])
def test_error_body_containing_token_is_redacted_before_storage(gw, monkeypatch, leak, caplog):
    seen = []
    _wire_real_http(
        monkeypatch,
        httpx.Response(201, json={"token": "ghs_" + "k" * 36,
                                  "expires_at": "2099-01-01T00:00:00Z"}),
        httpx.Response(401, json={"message": f"Bad credentials {leak}"}),
        seen)
    r = pend(gw.db, gw.org)
    out = gw.c(gw.owner).post(f"/orgs/{gw.org.id}/approvals/{r.tool_call_id}/approve")
    assert out.status_code == 200 and out.json()["status"] == "failed"
    row = gw.db.get(ToolCall, r.tool_call_id, populate_existing=True)
    assert "401" in row.error and "[REDACTED]" in row.error
    secret = leak.split(" ")[-1]
    assert secret not in row.error and secret not in dump_all(gw.db)
    assert secret not in out.text and secret not in caplog.text
    assert ("ghs_" + "k" * 36) not in dump_all(gw.db)


def test_mint_failure_marks_failed_and_never_posts(gw, monkeypatch):
    seen = []
    _wire_real_http(monkeypatch, httpx.Response(403, json={"message": "no"}),
                    httpx.Response(201, json={"id": 1}), seen)
    r = pend(gw.db, gw.org)
    out = gw.c(gw.owner).post(f"/orgs/{gw.org.id}/approvals/{r.tool_call_id}/approve")
    assert out.json()["status"] == "failed"
    assert [k for k, _ in seen] == ["mint"]  # the write request was never sent


TRAVERSAL = [
    "a\n/../../../../repos/o/other/contents/s",  # newline hid `..` from the old lookahead
    "a\n", "../x", "a/../b", "a/./b", "a//b", "/etc/passwd", "..", "a/..", "a\tb", "a\rb",
]


@pytest.mark.parametrize("path", TRAVERSAL)
def test_path_traversal_variants_never_reach_the_client(gw, spies, path):
    """Regression (review F1): a newline let `..` segments through the schema and httpx then
    collapsed the URL onto another API endpoint, bypassing the repo allowlist."""
    r = gateway.execute(gw.db, gw.org.id, "get_file_at_sha",
                        {"repo": R, "path": path, "sha": "abc1234"})
    assert r.status == "denied" and spies == []


@pytest.mark.parametrize("field,value", [("repo", R + "\n"), ("sha", "abc1234\n")])
def test_trailing_newline_is_rejected_in_repo_and_sha(gw, spies, field, value):
    args = {"repo": R, "path": "README.md", "sha": "abc1234", field: value}
    r = gateway.execute(gw.db, gw.org.id, "get_file_at_sha", args)
    assert r.status == "denied" and spies == []


def test_http_client_refuses_dot_segments_even_if_schema_is_bypassed():
    import pytest as _pt

    from app.services.github_app import GitHubError, HttpGitHubClient
    c = HttpGitHubClient.__new__(HttpGitHubClient)
    for bad in ("a/../b", "a\n/../x", "./a", "a//b", "a\x00b"):
        with _pt.raises(GitHubError):
            c.get_file_at_sha("o/r", bad, "abc1234")
