"""Week 4 'done when': ask the agent to comment on a PR -> it stops at pending_approval ->
the owner approves through the API -> the comment posts once -> the audit log shows every step.
Fake GitHub writer, fake LLM, test database. No network."""
from sqlalchemy import select

from app.mcp import github_tools
from app.models import Approval, AuditLog, ToolCall
from tests.gw_support import actions, run_agent, script_llm

COMMENT = {"tool": "post_pr_comment",
           "args": {"repo": "acme/app", "number": 2, "body": "LGTM, ship it."}}


def test_comment_on_pr_end_to_end(gw, monkeypatch):
    script_llm(monkeypatch, COMMENT, {"final": "I proposed a comment on PR 2; it posted."})
    owner = gw.c(gw.owner)

    # 1. ask the agent: it must stop at pending_approval, nothing posted
    run = run_agent(gw, gw.owner, "comment 'LGTM, ship it.' on PR 2 of acme/app")
    assert run["status"] == "awaiting_approval"
    assert github_tools.FAKE_WRITER_CALLS == []
    pending = owner.get(f"/orgs/{gw.org.id}/approvals?status=pending").json()
    assert len(pending) == 1 and pending[0]["tool"] == "post_pr_comment"
    call_id = pending[0]["id"]

    # 2. approve (twice): exactly one real write
    first = owner.post(f"/orgs/{gw.org.id}/approvals/{call_id}/approve")
    second = owner.post(f"/orgs/{gw.org.id}/approvals/{call_id}/approve")
    assert first.status_code == 200 and first.json()["status"] == "executed"
    assert second.status_code == 200 and second.json()["status"] == "executed"
    assert len(github_tools.FAKE_WRITER_CALLS) == 1
    assert github_tools.FAKE_WRITER_CALLS[0] == {
        "op": "post_pr_comment", "repo": "acme/app", "number": 2, "body": "LGTM, ship it.",
        "has_token": True,
    }

    # 3. the run resumed and finished
    done = owner.get(f"/orgs/{gw.org.id}/agent/runs/{run['id']}").json()
    assert done["status"] == "completed"

    # 4. one approval row, one executed call, and the audit trail in order
    gw.db.expire_all()
    assert len(gw.db.scalars(select(Approval)).all()) == 1
    assert gw.db.get(ToolCall, call_id).status == "executed"
    trail = actions(gw.db, gw.org)
    print("\nAUDIT TRAIL:", *trail, sep="\n  ")
    print("WRITER CALLS:", github_tools.FAKE_WRITER_CALLS)
    order = ["tool.requested", "tool.pending_approval", "approval.approved",
             "tool.executing", "tool.executed"]
    idx = [trail.index(a) for a in order]
    assert idx == sorted(idx), trail
    assert trail.count("tool.executed") == 1
    api_audit = owner.get(f"/orgs/{gw.org.id}/audit?limit=50").json()
    assert {r["action"] for r in api_audit} >= set(order)
    approved = gw.db.scalar(select(AuditLog).where(AuditLog.action == "approval.approved"))
    assert approved.actor == f"user:{gw.owner.id}"
