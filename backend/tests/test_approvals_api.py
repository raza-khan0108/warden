"""Approvals API + service: the write path is reachable only through a recorded human approval."""
import threading
import uuid
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select, update

from app.db import SessionLocal
from app.mcp import gateway, github_tools
from app.models import Approval, AuditLog, ToolCall, ToolPolicy
from app.services import approvals as svc
from tests.gw_support import actions, pend


def base(org):
    return f"/orgs/{org.id}/approvals"


def past(db, tc_id, seconds=1):
    db.execute(update(ToolCall).where(ToolCall.id == tc_id)
               .values(expires_at=datetime.now(timezone.utc) - timedelta(seconds=seconds)))
    db.commit()


def row(db, tc_id):
    return db.get(ToolCall, tc_id, populate_existing=True)


# ------------------------------------------------- 1. never executes without an approve row

def test_pending_write_never_executes_on_its_own(gw):
    tc = pend(gw.db, gw.org).tool_call_id
    assert row(gw.db, tc).status == "pending_approval"
    assert github_tools.FAKE_WRITER_CALLS == []


def test_status_forced_to_approved_without_approval_row_does_not_execute(gw):
    tc = pend(gw.db, gw.org).tool_call_id
    gw.db.execute(update(ToolCall).where(ToolCall.id == tc).values(status="approved"))
    gw.db.commit()
    res = gateway.execute_approved(gw.db, gw.org.id, tc)
    assert res.status == "approved"
    assert github_tools.FAKE_WRITER_CALLS == []
    assert "tool.executing" not in actions(gw.db, gw.org)


def test_approvals_row_with_reject_decision_does_not_execute(gw):
    tc = pend(gw.db, gw.org).tool_call_id
    gw.db.add(Approval(org_id=gw.org.id, tool_call_id=tc, decided_by=gw.owner.id,
                       decision="reject"))
    gw.db.execute(update(ToolCall).where(ToolCall.id == tc).values(status="approved"))
    gw.db.commit()
    assert gateway.execute_approved(gw.db, gw.org.id, tc).status == "approved"
    assert github_tools.FAKE_WRITER_CALLS == []
    assert row(gw.db, tc).status == "approved"  # never claimed


def test_approval_row_but_status_not_approved_does_not_execute(gw):
    """Approvals row exists but the call is still pending: the atomic claim refuses it."""
    tc = pend(gw.db, gw.org).tool_call_id
    gw.db.add(Approval(org_id=gw.org.id, tool_call_id=tc, decided_by=gw.owner.id,
                       decision="approve"))
    gw.db.commit()
    assert gateway.execute_approved(gw.db, gw.org.id, tc).status == "pending_approval"
    assert github_tools.FAKE_WRITER_CALLS == []


def test_execute_approved_wrong_org_or_missing_is_refused(gw):
    tc = pend(gw.db, gw.org).tool_call_id
    gw.db.add(Approval(org_id=gw.org.id, tool_call_id=tc, decided_by=gw.owner.id,
                       decision="approve"))
    gw.db.execute(update(ToolCall).where(ToolCall.id == tc).values(status="approved"))
    gw.db.commit()
    assert gateway.execute_approved(gw.db, gw.org_b.id, tc).status == "denied"
    assert gateway.execute_approved(gw.db, gw.org.id, uuid.uuid4()).status == "denied"
    assert github_tools.FAKE_WRITER_CALLS == []


def test_approve_unknown_id_404(gw):
    c = gw.c(gw.owner)
    assert c.post(f"{base(gw.org)}/{uuid.uuid4()}/approve").status_code == 404
    assert c.post(f"{base(gw.org)}/{uuid.uuid4()}/reject").status_code == 404
    assert c.post(f"{base(gw.org)}/not-a-uuid/approve").status_code == 422


# --------------------------------------------------------------- 2. exactly once

def test_approve_twice_executes_once_and_second_returns_stored_result(gw):
    tc = pend(gw.db, gw.org).tool_call_id
    c = gw.c(gw.owner)
    r1 = c.post(f"{base(gw.org)}/{tc}/approve")
    r2 = c.post(f"{base(gw.org)}/{tc}/approve")
    assert r1.status_code == r2.status_code == 200
    assert r1.json()["status"] == r2.json()["status"] == "executed"
    assert r1.json()["result"] == r2.json()["result"]
    assert len(github_tools.FAKE_WRITER_CALLS) == 1
    assert gw.db.scalar(select(func.count()).select_from(Approval)) == 1
    assert actions(gw.db, gw.org).count("tool.executed") == 1


def test_concurrent_approvals_via_http_execute_once(gw):
    tc = pend(gw.db, gw.org).tool_call_id
    clients = [gw.c(gw.owner) for _ in range(6)]
    out = []

    def go(c):
        out.append(c.post(f"{base(gw.org)}/{tc}/approve").status_code)

    ts = [threading.Thread(target=go, args=(c,)) for c in clients]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert len(github_tools.FAKE_WRITER_CALLS) == 1
    assert set(out) == {200}
    assert row(gw.db, tc).status == "executed"
    assert gw.db.scalar(select(func.count()).select_from(Approval)) == 1


def test_concurrent_approve_and_reject_has_one_winner_and_never_both(gw):
    tc = pend(gw.db, gw.org).tool_call_id
    owner = gw.owner
    results = []

    def go(kind):
        s = SessionLocal()
        try:
            try:
                if kind == "a":
                    results.append(("a", svc.approve(s, gw.org.id, tc, owner).status))
                else:
                    results.append(("r", svc.reject(s, gw.org.id, tc, owner, "x").status))
            except svc.ApprovalError as e:
                results.append((kind, e.status_code))
        finally:
            s.close()

    ts = [threading.Thread(target=go, args=(k,)) for k in "arararar"]
    [t.start() for t in ts]
    [t.join() for t in ts]
    final = row(gw.db, tc).status
    assert final in {"executed", "rejected"}
    assert gw.db.scalar(select(func.count()).select_from(Approval)) == 1
    assert len(github_tools.FAKE_WRITER_CALLS) == (1 if final == "executed" else 0)


def test_failed_write_is_not_retried_by_second_approve(gw, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("github 500")

    monkeypatch.setattr(github_tools, "run_write", boom)
    tc = pend(gw.db, gw.org).tool_call_id
    c = gw.c(gw.owner)
    r = c.post(f"{base(gw.org)}/{tc}/approve")
    assert r.status_code == 200 and r.json()["status"] == "failed"
    calls = []
    monkeypatch.setattr(github_tools, "run_write", lambda *a, **k: calls.append(1) or {})
    assert c.post(f"{base(gw.org)}/{tc}/approve").json()["status"] == "failed"
    assert calls == []


# --------------------------------------------------- 3. rejected / expired never execute

def test_rejected_never_executes_and_cannot_be_approved(gw):
    tc = pend(gw.db, gw.org).tool_call_id
    c = gw.c(gw.owner)
    r = c.post(f"{base(gw.org)}/{tc}/reject", json={"reason": "nope"})
    assert r.status_code == 200 and r.json()["status"] == "rejected"
    assert r.json()["decision"] == "reject" and r.json()["decision_reason"] == "nope"
    assert c.post(f"{base(gw.org)}/{tc}/approve").status_code == 409
    assert gateway.execute_approved(gw.db, gw.org.id, tc).status == "rejected"
    assert github_tools.FAKE_WRITER_CALLS == []
    # repeat reject is idempotent
    assert c.post(f"{base(gw.org)}/{tc}/reject").status_code == 200
    assert gw.db.scalar(select(func.count()).select_from(Approval)) == 1
    assert "approval.rejected" in actions(gw.db, gw.org)


def test_reject_body_validation(gw):
    tc = pend(gw.db, gw.org).tool_call_id
    c = gw.c(gw.owner)
    assert c.post(f"{base(gw.org)}/{tc}/reject", json={"reason": "x" * 1001}).status_code == 422
    assert c.post(f"{base(gw.org)}/{tc}/reject", json={"extra": 1}).status_code == 422
    assert row(gw.db, tc).status == "pending_approval"


def test_approve_after_expiry_409_and_expired_audited(gw):
    tc = pend(gw.db, gw.org).tool_call_id
    past(gw.db, tc)
    c = gw.c(gw.owner)
    assert c.post(f"{base(gw.org)}/{tc}/approve").status_code == 409
    assert row(gw.db, tc).status == "expired"
    assert gw.db.scalar(select(func.count()).select_from(Approval)) == 0
    assert github_tools.FAKE_WRITER_CALLS == []
    ev = gw.db.scalars(select(AuditLog).where(AuditLog.action == "approval.expired")).all()
    assert len(ev) == 1 and ev[0].meta["tool_call_id"] == str(tc) and ev[0].org_id == gw.org.id
    # still 409 afterwards (now it is `expired`, not pending), and reject is also 409
    assert c.post(f"{base(gw.org)}/{tc}/approve").status_code == 409
    assert c.post(f"{base(gw.org)}/{tc}/reject").status_code == 409


def test_reject_after_expiry_409(gw):
    tc = pend(gw.db, gw.org).tool_call_id
    past(gw.db, tc)
    assert gw.c(gw.owner).post(f"{base(gw.org)}/{tc}/reject").status_code == 409
    assert row(gw.db, tc).status == "expired"


def test_list_lazily_expires_stale_calls(gw):
    tc = pend(gw.db, gw.org).tool_call_id
    past(gw.db, tc)
    rows = gw.c(gw.owner).get(base(gw.org) + "?status=pending").json()
    assert rows == []
    assert row(gw.db, tc).status == "expired"
    assert "approval.expired" in actions(gw.db, gw.org)
    listed = gw.c(gw.owner).get(base(gw.org) + "?status=expired").json()
    assert [x["id"] for x in listed] == [str(tc)]


def test_execute_approved_refuses_expired_even_with_approve_row(gw):
    tc = pend(gw.db, gw.org).tool_call_id
    gw.db.add(Approval(org_id=gw.org.id, tool_call_id=tc, decided_by=gw.owner.id,
                       decision="approve"))
    gw.db.execute(update(ToolCall).where(ToolCall.id == tc).values(status="approved"))
    gw.db.commit()
    past(gw.db, tc)
    assert gateway.execute_approved(gw.db, gw.org.id, tc).status == "approved"
    assert github_tools.FAKE_WRITER_CALLS == []


# ------------------------------------------------------------------ 4. cross-org

def test_other_org_owner_cannot_see_or_decide_org_a_calls(gw):
    tc = pend(gw.db, gw.org).tool_call_id
    cb = gw.c(gw.owner_b)
    # via own org: indistinguishable from missing
    assert cb.post(f"{base(gw.org_b)}/{tc}/approve").status_code == 404
    assert cb.post(f"{base(gw.org_b)}/{tc}/reject").status_code == 404
    assert cb.get(base(gw.org_b)).json() == []
    # via org A's path: not a member
    assert cb.get(base(gw.org)).status_code == 403
    assert cb.post(f"{base(gw.org)}/{tc}/approve").status_code == 403
    assert cb.post(f"{base(gw.org)}/{tc}/reject").status_code == 403
    assert row(gw.db, tc).status == "pending_approval"
    assert github_tools.FAKE_WRITER_CALLS == []


def test_listing_is_org_scoped(gw):
    pend(gw.db, gw.org)
    pend(gw.db, gw.org_b, args={"repo": "other/secret", "number": 1, "body": "b"})
    a = gw.c(gw.owner).get(base(gw.org)).json()
    b = gw.c(gw.owner_b).get(base(gw.org_b)).json()
    assert len(a) == len(b) == 1 and a[0]["id"] != b[0]["id"]
    assert a[0]["args"]["repo"] == "acme/app" and b[0]["args"]["repo"] == "other/secret"


def test_cross_org_and_non_installed_repo_refused_by_gateway(gw):
    for repo in ("other/secret", "acme/unconnected"):
        r = pend(gw.db, gw.org, args={"repo": repo, "number": 1, "body": "x"})
        assert r.status == "denied" and "not connected" in r.error
    assert gw.db.scalar(select(func.count()).select_from(ToolCall)
                        .where(ToolCall.status == "pending_approval")) == 0
    assert github_tools.FAKE_WRITER_CALLS == []


def test_org_without_github_integration_is_refused(gw, make_user, make_org):
    from app.models import Repository

    lone = make_org(make_user("lone"))
    gw.db.add(Repository(org_id=lone.id, github_repo_id=999, full_name="acme/app",
                         default_branch="main"))
    gw.db.commit()  # repository row but NO integration -> no installation to act through
    assert pend(gw.db, lone).status == "denied"


def test_repo_disconnected_between_request_and_approval_fails_not_executes(gw):
    tc = pend(gw.db, gw.org).tool_call_id
    gw.db.execute(update(ToolCall).where(ToolCall.id == tc).values(repository_id=None))
    gw.db.commit()
    r = gw.c(gw.owner).post(f"{base(gw.org)}/{tc}/approve")
    assert r.status_code == 200 and r.json()["status"] == "failed"
    assert github_tools.FAKE_WRITER_CALLS == []


# ------------------------------------------------------- 13. roles + authentication

def test_member_gets_403_and_unauthenticated_401(gw, client):
    tc = pend(gw.db, gw.org).tool_call_id
    m = gw.c(gw.member)
    assert m.get(base(gw.org)).status_code == 403
    assert m.post(f"{base(gw.org)}/{tc}/approve").status_code == 403
    assert m.post(f"{base(gw.org)}/{tc}/reject", json={}).status_code == 403
    assert client.get(base(gw.org)).status_code == 401
    assert client.post(f"{base(gw.org)}/{tc}/approve").status_code == 401
    assert client.post(f"{base(gw.org)}/{tc}/reject").status_code == 401
    assert row(gw.db, tc).status == "pending_approval"
    assert github_tools.FAKE_WRITER_CALLS == []


def test_response_shape_and_decision_fields(gw):
    tc = pend(gw.db, gw.org).tool_call_id
    c = gw.c(gw.owner)
    item = c.get(base(gw.org)).json()[0]
    assert item["status"] == "pending_approval" and item["risk"] == "write"
    assert item["tool"] == "post_pr_comment" and item["args"]["body"] == "hi"
    assert item["decision"] is None and item["expires_at"]
    r = c.post(f"{base(gw.org)}/{tc}/approve").json()
    assert r["decision"] == "approve" and r["decided_by"] == str(gw.owner.id)
    assert r["executed_at"] and r["result"]["html_url"]


def test_status_filter_values(gw):
    t1 = pend(gw.db, gw.org).tool_call_id
    t2 = pend(gw.db, gw.org, args={"repo": "acme/app", "number": 3, "body": "b"}).tool_call_id
    c = gw.c(gw.owner)
    c.post(f"{base(gw.org)}/{t1}/approve")
    assert [x["id"] for x in c.get(base(gw.org) + "?status=pending").json()] == [str(t2)]
    assert [x["id"] for x in c.get(base(gw.org) + "?status=executed").json()] == [str(t1)]
    assert len(c.get(base(gw.org)).json()) == 2
    assert c.get(base(gw.org) + "?status=bogus").json() == []


def test_create_issue_through_approval(gw):
    tc = pend(gw.db, gw.org, "create_issue",
              {"repo": "acme/app", "title": "t", "body": "b", "labels": ["bug"]}).tool_call_id
    assert github_tools.FAKE_WRITER_CALLS == []
    r = gw.c(gw.owner).post(f"{base(gw.org)}/{tc}/approve")
    assert r.status_code == 200 and r.json()["status"] == "executed"
    assert github_tools.FAKE_WRITER_CALLS == [
        {"op": "create_issue", "repo": "acme/app", "title": "t", "body": "b",
         "labels": ["bug"], "has_token": True}]


# ------------------------------------- 10. read calls forced to need approval

def test_read_forced_to_need_approval_appears_in_pending_list_and_runs_on_approve(gw):
    """A read tightened to requires_approval is risk='read' but pending_approval: the owner must
    be able to see it in the inbox, and approving it runs the read (never a write)."""
    gw.db.add(ToolPolicy(org_id=gw.org.id, tool="get_issue", risk="read", requires_approval=True))
    gw.db.commit()
    r = gateway.execute(gw.db, gw.org.id, "get_issue", {"repo": "acme/app", "number": 1})
    assert r.status == "pending_approval"
    c = gw.c(gw.owner)
    ids = [x["id"] for x in c.get(base(gw.org) + "?status=pending").json()]
    assert str(r.tool_call_id) in ids
    out = c.post(f"{base(gw.org)}/{r.tool_call_id}/approve")
    assert out.status_code == 200 and out.json()["status"] == "executed"
    assert out.json()["result"]["issue"]["title"] == "bug"
    assert github_tools.FAKE_WRITER_CALLS == []


def test_completed_reads_are_not_listed_as_pending(gw):
    r = gateway.execute(gw.db, gw.org.id, "get_issue", {"repo": "acme/app", "number": 1})
    assert r.status == "completed"
    ids = [x["id"] for x in gw.c(gw.owner).get(base(gw.org) + "?status=pending").json()]
    assert str(r.tool_call_id) not in ids


def test_approve_retries_a_call_stuck_in_approved_exactly_once(gw):
    """Process died after the approval commit but before the claim: a repeat approve finishes
    the job, and a third approve does nothing more (at-most-once)."""
    r = gateway.execute(gw.db, gw.org.id, "post_pr_comment",
                        {"repo": "acme/app", "number": 1, "body": "hi"})
    c = gw.c(gw.owner)
    row = gw.db.get(ToolCall, r.tool_call_id)
    gw.db.add(Approval(org_id=gw.org.id, tool_call_id=r.tool_call_id, decided_by=gw.owner.id,
                       decision="approve", args_sha256=row.args_sha256))
    row.status = "approved"
    gw.db.commit()
    assert github_tools.FAKE_WRITER_CALLS == []
    assert c.post(f"{base(gw.org)}/{r.tool_call_id}/approve").json()["status"] == "executed"
    assert c.post(f"{base(gw.org)}/{r.tool_call_id}/approve").json()["status"] == "executed"
    assert len(github_tools.FAKE_WRITER_CALLS) == 1
