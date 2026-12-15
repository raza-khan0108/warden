"""approvals.supersede: retires a pending call without ever reaching a write path."""
import json
import threading

from sqlalchemy import func, select

from app.db import SessionLocal
from app.mcp import github_tools
from app.models import Approval, AuditLog, ToolCall
from app.services import approvals as svc
from tests.gw_support import pend

SECRET_BODY = "UNIQUE-BODY-MARKER-9137"


def row(db, tc_id):
    return db.get(ToolCall, tc_id, populate_existing=True)


def sup_logs(db, org):
    db.commit()
    return list(db.scalars(select(AuditLog).where(
        AuditLog.org_id == org.id, AuditLog.action == "tool.superseded")))


def test_supersede_pending_expires_and_audits(gw):
    tc = pend(gw.db, gw.org).tool_call_id
    out = svc.supersede(gw.db, gw.org.id, tc, "new head sha")
    assert out.status == "expired" and out.decided_at is not None
    assert row(gw.db, tc).status == "expired"
    logs = sup_logs(gw.db, gw.org)
    assert len(logs) == 1
    assert logs[0].target == "post_pr_comment"
    assert logs[0].meta["reason"] == "new head sha"
    assert logs[0].meta["tool_call_id"] == str(tc)
    assert gw.db.scalar(select(func.count()).select_from(Approval)) == 0
    assert github_tools.FAKE_WRITER_CALLS == []


def test_supersede_after_execute_or_reject_changes_nothing(gw):
    done = pend(gw.db, gw.org).tool_call_id
    svc.approve(gw.db, gw.org.id, done, gw.owner)
    assert len(github_tools.FAKE_WRITER_CALLS) == 1
    assert svc.supersede(gw.db, gw.org.id, done, "x").status == "executed"
    rej = pend(gw.db, gw.org, args={"repo": "acme/app", "number": 3, "body": "y"}).tool_call_id
    svc.reject(gw.db, gw.org.id, rej, gw.owner, "no")
    assert svc.supersede(gw.db, gw.org.id, rej, "x").status == "rejected"
    assert row(gw.db, done).status == "executed" and row(gw.db, rej).status == "rejected"
    assert sup_logs(gw.db, gw.org) == []
    assert len(github_tools.FAKE_WRITER_CALLS) == 1


def test_supersede_is_idempotent(gw):
    tc = pend(gw.db, gw.org).tool_call_id
    svc.supersede(gw.db, gw.org.id, tc, "a")
    assert svc.supersede(gw.db, gw.org.id, tc, "b").status == "expired"
    assert len(sup_logs(gw.db, gw.org)) == 1


def test_approve_after_supersede_is_409_and_never_writes(gw):
    tc = pend(gw.db, gw.org).tool_call_id
    svc.supersede(gw.db, gw.org.id, tc, "stale")
    r = gw.c(gw.owner).post(f"/orgs/{gw.org.id}/approvals/{tc}/approve")
    assert r.status_code == 409
    r = gw.c(gw.owner).post(f"/orgs/{gw.org.id}/approvals/{tc}/reject")
    assert r.status_code == 409
    assert github_tools.FAKE_WRITER_CALLS == []
    assert gw.db.scalar(select(func.count()).select_from(Approval)) == 0
    assert row(gw.db, tc).status == "expired"


def test_superseded_call_with_agent_run_is_not_resumed(gw, monkeypatch):
    from app.agents import gateway_agent

    calls = []
    monkeypatch.setattr(gateway_agent, "resume_run", lambda *a, **k: calls.append(a))
    tc = pend(gw.db, gw.org).tool_call_id
    svc.supersede(gw.db, gw.org.id, tc, "stale")
    assert gw.c(gw.owner).post(f"/orgs/{gw.org.id}/approvals/{tc}/approve").status_code == 409
    assert calls == []


def test_supersede_org_isolation(gw):
    tc = pend(gw.db, gw.org).tool_call_id
    try:
        svc.supersede(gw.db, gw.org_b.id, tc, "x")
        raise AssertionError("expected 404")
    except svc.ApprovalError as e:
        assert e.status_code == 404
    gw.db.rollback()
    assert row(gw.db, tc).status == "pending_approval"
    assert sup_logs(gw.db, gw.org) == [] and sup_logs(gw.db, gw.org_b) == []


def test_audit_row_has_no_args_content(gw):
    tc = pend(gw.db, gw.org,
              args={"repo": "acme/app", "number": 2, "body": SECRET_BODY}).tool_call_id
    svc.supersede(gw.db, gw.org.id, tc, "stale")
    (log,) = sup_logs(gw.db, gw.org)
    blob = json.dumps(log.meta) + (log.target or "") + log.actor
    assert SECRET_BODY not in blob and "args" not in log.meta


def test_concurrent_supersede_vs_approve_one_winner(gw):
    tc = pend(gw.db, gw.org).tool_call_id
    owner = gw.owner

    def go(kind):
        s = SessionLocal()
        try:
            try:
                if kind == "a":
                    svc.approve(s, gw.org.id, tc, owner)
                else:
                    svc.supersede(s, gw.org.id, tc, "race")
            except svc.ApprovalError:
                pass
        finally:
            s.close()

    ts = [threading.Thread(target=go, args=(k,)) for k in "asasasas"]
    [t.start() for t in ts]
    [t.join() for t in ts]
    final = row(gw.db, tc).status
    assert final in {"executed", "expired"}
    n_approvals = gw.db.scalar(select(func.count()).select_from(Approval))
    if final == "executed":
        assert len(github_tools.FAKE_WRITER_CALLS) == 1 and n_approvals == 1
        assert sup_logs(gw.db, gw.org) == []
    else:
        assert github_tools.FAKE_WRITER_CALLS == [] and n_approvals == 0
        assert len(sup_logs(gw.db, gw.org)) == 1
