"""Week 5 'done when': signed pull_request webhook -> review task -> pending post_pr_comment ->
owner approves through the API -> exactly one (fake) write -> review `posted` -> audit trail.
Scripted provider, fake GitHub, test database. No network."""
import json

from sqlalchemy import select

from app.agents import pr_review as pr
from app.mcp import github_tools
from app.models import Approval, ToolCall
from app.services.github_app import set_fake_github_data
from app.services.llm_limits import LimitManager
from app.services.llm_router import LLMRouter
from app.workers import tasks
from tests.gw_support import actions
from tests.pr_review_support import SHA1, post_event, pr_payload, reviews
from tests.test_pr_review_agent import DIFF, GOOD, Scripted


def test_pull_request_to_approved_comment(gw, client, monkeypatch):
    gw.repo.auto_review_prs = True
    gw.repo.is_private = False
    gw.db.commit()
    set_fake_github_data({
        "pulls": {"acme/app": [{"number": 5, "title": "Add eval", "body": "x", "state": "open"}]},
        "diffs": {"acme/app#5": DIFF},
    })
    queued: list[tuple[str, str]] = []
    monkeypatch.setattr(tasks.run_pr_review, "delay", lambda o, r: queued.append((o, r)))
    monkeypatch.setattr(tasks.run_ingestion_job, "delay", lambda *a: None)
    provider = Scripted(json.dumps(GOOD))
    monkeypatch.setattr(pr, "build_router", lambda: LLMRouter([provider], limits=LimitManager()))

    # 1. signed webhook -> one queued review + one task; nothing written
    r = post_event(client, pr_payload(gw.repo, sha=SHA1))
    assert r.status_code == 200
    (rev,) = reviews(gw.db)
    assert rev.status == "queued" and queued == [(str(gw.org.id), str(rev.id))]
    assert github_tools.FAKE_WRITER_CALLS == []

    # 2. the worker runs the task body -> pending comment, still nothing posted
    assert tasks.process_review(gw.org.id, rev.id) == "awaiting_approval"
    (rev,) = reviews(gw.db)
    assert rev.tool_call_id is not None and github_tools.FAKE_WRITER_CALLS == []
    owner = gw.c(gw.owner)
    pending = owner.get(f"/orgs/{gw.org.id}/approvals?status=pending").json()
    assert [p["id"] for p in pending] == [str(rev.tool_call_id)]
    assert pending[0]["tool"] == "post_pr_comment"
    listed = gw.c(gw.member).get(f"/orgs/{gw.org.id}/repos/{gw.repo.id}/reviews").json()
    assert listed[0]["status"] == "awaiting_approval" and len(listed[0]["findings"]) == 2

    # 3. the owner approves (twice): exactly one write; the review follows
    call_id = str(rev.tool_call_id)
    first = owner.post(f"/orgs/{gw.org.id}/approvals/{call_id}/approve")
    second = owner.post(f"/orgs/{gw.org.id}/approvals/{call_id}/approve")
    assert first.json()["status"] == "executed" and second.json()["status"] == "executed"
    assert len(github_tools.FAKE_WRITER_CALLS) == 1
    w = github_tools.FAKE_WRITER_CALLS[0]
    assert (w["op"], w["repo"], w["number"]) == ("post_pr_comment", "acme/app", 5)
    assert "Warden review (draft)" in w["body"]
    gw.db.expire_all()
    assert gw.db.get(ToolCall, call_id).status == "executed"
    assert len(gw.db.scalars(select(Approval)).all()) == 1
    assert reviews(gw.db)[0].status == "posted"

    # 4. audit trail in order
    trail = actions(gw.db, gw.org)
    order = ["tool.requested", "tool.pending_approval", "approval.approved",
             "tool.executing", "tool.executed"]
    idx = [trail.index(a) for a in order]
    assert idx == sorted(idx), trail
    assert trail.count("tool.executed") == 1
