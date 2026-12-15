"""Smoke tests for the MCP gateway (offline: fake GitHub, fake writer)."""
import threading
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import func, select, text, update
from sqlalchemy.exc import DBAPIError, IntegrityError

from app.db import SessionLocal
from app.mcp import gateway, github_tools
from app.mcp.gateway import RunContext
from app.mcp.redact import redact
from app.models import Approval, AuditLog, ToolCall, ToolPolicy, User
from app.services.github_app import set_fake_github_data


@pytest.fixture(autouse=True)
def _writer():
    github_tools.reset_fake_writer()
    yield
    github_tools.reset_fake_writer()


@pytest.fixture
def w(db, make_user, make_org, make_repo, client_for, add_member):
    owner, member, other = make_user("o"), make_user("m"), make_user("x")
    org = make_org(owner)
    add_member(org, member)
    org_b = make_org(other)
    repo = make_repo(org, "acme/app")
    make_repo(org_b, "other/secret")
    set_fake_github_data({
        "issues": {"acme/app": [{"number": 1, "title": "bug", "body": "b", "state": "open"}]},
        "pulls": {"acme/app": [{"number": 2, "title": "pr", "state": "open"}]},
        "diffs": {"acme/app#2": "diff --git a b"},
        "files": {"acme/app@abc1234:README.md": "hello"},
    })
    return dict(owner=owner, member=member, org=org, org_b=org_b, repo=repo, c=client_for, db=db)


def _count(db, model, org):
    return db.scalar(select(func.count()).select_from(model).where(model.org_id == org.id))


def _actions(db, org):
    return [r.action for r in db.scalars(
        select(AuditLog).where(AuditLog.org_id == org.id).order_by(AuditLog.ts, AuditLog.id))]


def _pend(db, org, **kw):
    args = {"repo": "acme/app", "number": 2, "body": "hi"}
    return gateway.execute(db, org.id, "post_pr_comment", args, RunContext(**kw))


def test_read_tools_run_and_audit(w):
    db, org = w["db"], w["org"]
    r = gateway.execute(db, org.id, "get_issue", {"repo": "acme/app", "number": 1})
    assert r.status == "completed" and r.result["issue"]["title"] == "bug"
    r = gateway.execute(db, org.id, "get_pr_diff", {"repo": "acme/app", "number": 2})
    assert r.result["diff"].startswith("diff")
    r = gateway.execute(db, org.id, "get_file_at_sha",
                        {"repo": "acme/app", "path": "README.md", "sha": "abc1234"})
    assert r.result["content"] == "hello"
    assert gateway.execute(db, org.id, "list_pulls", {"repo": "acme/app"}).status == "completed"
    assert "tool.read" in _actions(db, org)


def test_write_stops_pending_and_never_calls_writer(w):
    db, org = w["db"], w["org"]
    r = _pend(db, org)
    assert r.status == "pending_approval"
    row = db.get(ToolCall, r.tool_call_id)
    assert row.expires_at > datetime.now(timezone.utc)
    assert github_tools.FAKE_WRITER_CALLS == []
    # execute_approved without an approvals row must not run it either
    assert gateway.execute_approved(db, org.id, row.id).status == "pending_approval"
    db.execute(update(ToolCall).where(ToolCall.id == row.id).values(status="approved"))
    db.commit()
    gateway.execute_approved(db, org.id, row.id)  # forced status but still no approval row
    assert github_tools.FAKE_WRITER_CALLS == []
    assert _actions(db, org)[:2] == ["tool.requested", "tool.pending_approval"]


def test_invalid_args_unknown_tool_and_foreign_repo_denied(w):
    db, org = w["db"], w["org"]
    bad = [
        ("post_pr_comment", {"repo": "acme/app", "number": 1, "body": "x" * 8001}),
        ("post_pr_comment", {"repo": "acme/app", "number": 1, "body": "x", "extra": 1}),
        ("create_issue", {"repo": "acme/app", "title": "t", "body": "", "labels": list("abcdef")}),
        ("nope", {"repo": "acme/app"}),
        ("get_issue", {"repo": "other/secret", "number": 1}),  # other org's repo
        ("get_issue", {"repo": "acme/unconnected", "number": 1}),
    ]
    for tool, args in bad:
        r = gateway.execute(db, org.id, tool, args)
        assert r.status == "denied", (tool, args)
    assert "tool.denied" in _actions(db, org)
    assert github_tools.FAKE_WRITER_CALLS == []


def test_policy_cannot_loosen_write_and_can_tighten_read(w):
    db, org = w["db"], w["org"]
    with pytest.raises(IntegrityError):
        db.add(ToolPolicy(org_id=org.id, tool="post_pr_comment", risk="write",
                          requires_approval=False))
        db.commit()
    db.rollback()
    db.add(ToolPolicy(org_id=org.id, tool="get_issue", risk="read", requires_approval=True))
    db.add(ToolPolicy(org_id=org.id, tool="get_pull", risk="read", requires_approval=False,
                      enabled=False))
    db.commit()
    assert gateway.execute(db, org.id, "get_issue",
                           {"repo": "acme/app", "number": 1}).status == "pending_approval"
    assert gateway.execute(db, org.id, "get_pull",
                           {"repo": "acme/app", "number": 2}).status == "denied"


def test_approve_flow_runs_once(w):
    db, org = w["db"], w["org"]
    tc = _pend(db, org).tool_call_id
    c = w["c"](w["owner"])
    base = f"/orgs/{org.id}/approvals"
    assert [x["id"] for x in c.get(base + "?status=pending").json()] == [str(tc)]
    r1 = c.post(f"{base}/{tc}/approve")
    assert r1.status_code == 200 and r1.json()["status"] == "executed", r1.text
    r2 = c.post(f"{base}/{tc}/approve")
    assert r2.status_code == 200 and r2.json()["status"] == "executed"
    assert len(github_tools.FAKE_WRITER_CALLS) == 1
    assert c.post(f"{base}/{tc}/reject", json={"reason": "late"}).status_code == 409
    ap = db.scalars(select(Approval).where(Approval.org_id == org.id)).all()
    assert len(ap) == 1 and ap[0].decided_by == w["owner"].id and ap[0].decision == "approve"
    assert _actions(db, org) == [
        "tool.requested", "tool.pending_approval", "approval.approved",
        "tool.executing", "tool.executed"]


def test_reject_and_expiry_never_execute(w):
    db, org = w["db"], w["org"]
    c = w["c"](w["owner"])
    base = f"/orgs/{org.id}/approvals"
    t1 = _pend(db, org, run_id=None).tool_call_id
    r = c.post(f"{base}/{t1}/reject", json={"reason": "no"})
    assert r.status_code == 200 and r.json()["status"] == "rejected"
    assert c.post(f"{base}/{t1}/approve").status_code == 409
    t2 = gateway.execute(db, org.id, "post_pr_comment",
                         {"repo": "acme/app", "number": 3, "body": "z"}).tool_call_id
    db.execute(update(ToolCall).where(ToolCall.id == t2)
               .values(expires_at=datetime.now(timezone.utc) - timedelta(seconds=1)))
    db.commit()
    assert c.post(f"{base}/{t2}/approve").status_code == 409
    assert db.get(ToolCall, t2, populate_existing=True).status == "expired"
    assert "approval.expired" in _actions(db, org)
    assert github_tools.FAKE_WRITER_CALLS == []


def test_authz_and_cross_org(w):
    db, org = w["db"], w["org"]
    tc = _pend(db, org).tool_call_id
    base = f"/orgs/{org.id}/approvals"
    assert w["c"](w["member"]).post(f"{base}/{tc}/approve").status_code == 403
    assert w["c"](w["member"]).get(base).status_code == 403
    assert w["c"](w["member"]).get(f"/orgs/{org.id}/audit").status_code == 403
    # owner of org B using their own org path cannot see/approve org A's call
    ob = db.scalar(select(ToolCall.org_id).limit(1))
    assert ob == org.id
    uid = db.scalar(
        text("select user_id from memberships where org_id=:o"), {"o": w["org_b"].id}
    )
    other_owner_client = w["c"](db.get(User, uid))
    r = other_owner_client.post(f"/orgs/{w['org_b'].id}/approvals/{tc}/approve")
    assert r.status_code == 404
    assert other_owner_client.post(f"/orgs/{org.id}/approvals/{tc}/approve").status_code == 403
    assert github_tools.FAKE_WRITER_CALLS == []


def test_concurrent_approve_executes_once(w):
    db, org = w["db"], w["org"]
    tc = _pend(db, org).tool_call_id
    owner = w["owner"]
    results = []

    def go():
        s = SessionLocal()
        try:
            from app.services import approvals
            results.append(approvals.approve(s, org.id, tc, owner).status)
        finally:
            s.close()

    ts = [threading.Thread(target=go) for _ in range(5)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert len(github_tools.FAKE_WRITER_CALLS) == 1
    assert set(results) <= {"approved", "executing", "executed"}  # losers see stored state
    assert db.get(ToolCall, tc, populate_existing=True).status == "executed"


def test_audit_append_only_and_api(w):
    db, org = w["db"], w["org"]
    _pend(db, org)
    for sql in ("UPDATE audit_logs SET actor='x'", "DELETE FROM audit_logs",
                "TRUNCATE audit_logs"):
        with pytest.raises(DBAPIError):
            db.execute(text(sql))
            db.commit()
        db.rollback()
    c = w["c"](w["owner"])
    rows = c.get(f"/orgs/{org.id}/audit?action=tool.pending_approval&limit=500")
    assert rows.status_code == 422
    rows = c.get(f"/orgs/{org.id}/audit?action=tool.pending_approval")
    assert [r["action"] for r in rows.json()] == ["tool.pending_approval"]
    assert c.post(f"/orgs/{org.id}/audit", json={}).status_code == 405


def test_secrets_redacted(w):
    db, org = w["db"], w["org"]
    tok = "ghp_" + "a" * 36
    r = gateway.execute(db, org.id, "post_pr_comment",
                        {"repo": "acme/app", "number": 2, "body": f"see {tok} Bearer abcdefghijkl"})
    row = db.get(ToolCall, r.tool_call_id)
    assert tok not in str(row.args) and "abcdefghijkl" not in str(row.args)
    blob = str([a.meta for a in db.scalars(select(AuditLog))])
    assert tok not in blob
    out = redact({"authorization": "x1234567890", "k": ["sk-" + "b" * 30,
          "-----BEGIN PRIVATE KEY-----\nabc\n-----END PRIVATE KEY-----"]})
    assert "sk-b" not in str(out) and "BEGIN" not in str(out) and "x1234567890" not in str(out)


def test_idempotent_replay(w):
    db, org = w["db"], w["org"]
    a = _pend(db, org, idempotency_key="k1")
    b = _pend(db, org, idempotency_key="k1")
    assert a.tool_call_id == b.tool_call_id
    assert _count(db, ToolCall, org) == 1
