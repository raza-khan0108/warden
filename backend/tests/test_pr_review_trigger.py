"""pull_request webhook -> pr_reviews row + Celery task; supersede; decision sync. Offline."""
import pytest
from sqlalchemy import select

from app.models import AuditLog, ToolCall
from app.workers import tasks
from tests.gw_support import pend
from tests.pr_review_support import SHA1, SHA2, post_event, pr_payload, reviews


@pytest.fixture
def world(db, make_user, make_org, make_repo, delays, client, monkeypatch):
    org = make_org(make_user("o"))
    repo = make_repo(org)
    other_org = make_org(make_user("x"))
    other = make_repo(other_org, "o/x")
    other.auto_review_prs = True
    db.commit()
    review_calls: list[tuple[str, str]] = []
    monkeypatch.setattr(tasks.run_pr_review, "delay",
                        lambda org_id, rid: review_calls.append((org_id, rid)))
    return dict(db=db, org=org, repo=repo, other=other, other_org=other_org, c=client,
                tasks=review_calls, jobs=delays)


def enable(w):
    w["repo"].auto_review_prs = True
    w["db"].commit()


def test_auto_review_off_makes_no_review_but_ingests(world):
    w = world
    r = post_event(w["c"], pr_payload(w["repo"]))
    assert r.status_code == 200 and r.json() == {"status": "handled"}
    assert reviews(w["db"]) == [] and w["tasks"] == []
    assert len(w["jobs"]) == 1  # ingestion enqueue unchanged


def test_auto_review_on_one_review_one_task(world):
    w = world
    enable(w)
    post_event(w["c"], pr_payload(w["repo"]))
    (rev,) = reviews(w["db"])
    assert (rev.org_id, rev.repository_id, rev.pr_number, rev.head_sha, rev.status,
            rev.trigger) == (w["org"].id, w["repo"].id, 5, SHA1, "queued", "webhook")
    assert w["tasks"] == [(str(w["org"].id), str(rev.id))]
    assert len(w["jobs"]) == 1


def test_redelivery_and_second_event_same_sha_one_review(world):
    w = world
    enable(w)
    post_event(w["c"], pr_payload(w["repo"]), delivery="d-1")
    post_event(w["c"], pr_payload(w["repo"]), delivery="d-1")  # redelivery
    post_event(w["c"], pr_payload(w["repo"], action="reopened"), delivery="d-2")
    assert len(reviews(w["db"])) == 1 and len(w["tasks"]) == 1


@pytest.mark.parametrize("kw", [
    {"draft": True}, {"action": "closed"}, {"action": "labeled"}, {"state": "closed"},
    {"sha": "zz"}, {"sha": "a" * 39}, {"sha": "g" * 40},
])
def test_ineligible_pull_request_events_do_nothing(world, kw):
    w = world
    enable(w)
    r = post_event(w["c"], pr_payload(w["repo"], **kw))
    assert r.status_code == 200
    assert reviews(w["db"]) == [] and w["tasks"] == []


def test_missing_head_is_ignored(world):
    w = world
    enable(w)
    p = pr_payload(w["repo"])
    del p["pull_request"]["head"]
    assert post_event(w["c"], p).status_code == 200
    assert reviews(w["db"]) == [] and w["tasks"] == []


def test_issue_and_comment_events_never_review(world):
    w = world
    enable(w)
    issue = {"action": "opened", "issue": {"number": 5, "pull_request": {}},
             "repository": {"id": w["repo"].github_repo_id}}
    post_event(w["c"], issue, event="issues")
    post_event(w["c"], {**issue, "action": "created"}, event="issue_comment", delivery="d-2")
    assert reviews(w["db"]) == [] and w["tasks"] == []


def test_enqueue_failure_marks_failed_and_redelivery_retries(world, monkeypatch):
    w = world
    enable(w)

    def boom(*a):
        raise RuntimeError("broker down")

    monkeypatch.setattr(tasks.run_pr_review, "delay", boom)
    post_event(w["c"], pr_payload(w["repo"]), delivery="d-1")
    (rev,) = reviews(w["db"])
    assert rev.status == "failed" and "worker queue" in rev.skip_reason
    # broker back; GitHub redelivers
    monkeypatch.setattr(tasks.run_pr_review, "delay",
                        lambda o, r: w["tasks"].append((o, r)))
    post_event(w["c"], pr_payload(w["repo"]), delivery="d-1")
    (rev,) = reviews(w["db"])
    assert rev.status == "queued" and rev.skip_reason is None
    assert w["tasks"] == [(str(w["org"].id), str(rev.id))]
    post_event(w["c"], pr_payload(w["repo"]), delivery="d-1")  # again: nothing more
    assert len(w["tasks"]) == 1


def test_agent_failure_is_not_retried_by_redelivery(world):
    w = world
    enable(w)
    post_event(w["c"], pr_payload(w["repo"]))
    (rev,) = reviews(w["db"])
    rev.status, rev.skip_reason = "failed", "LLM error"
    w["db"].commit()
    post_event(w["c"], pr_payload(w["repo"]), delivery="d-9")
    assert reviews(w["db"])[0].status == "failed" and len(w["tasks"]) == 1


def test_new_sha_supersedes_pending_draft(world):
    w = world
    db = w["db"]
    enable(w)
    post_event(w["c"], pr_payload(w["repo"]))
    (old,) = reviews(db)
    res = pend(db, w["org"], args={"repo": "acme/app", "number": 5, "body": "draft"})
    old.status, old.tool_call_id = "awaiting_approval", res.tool_call_id
    db.commit()

    post_event(w["c"], pr_payload(w["repo"], action="synchronize", sha=SHA2), delivery="d-2")
    revs = reviews(db)
    assert [(r.head_sha, r.status) for r in revs] == [(SHA1, "superseded"), (SHA2, "queued")]
    assert db.get(ToolCall, res.tool_call_id).status == "expired"
    acts = [(a.action, a.meta.get("tool_call_id")) for a in db.scalars(
        select(AuditLog).where(AuditLog.org_id == w["org"].id))]
    assert ("tool.superseded", str(res.tool_call_id)) in acts
    assert len(w["tasks"]) == 2


def test_new_sha_supersedes_queued_but_not_posted_or_running(world):
    w = world
    db = w["db"]
    enable(w)
    post_event(w["c"], pr_payload(w["repo"], sha=SHA1), delivery="d-1")
    post_event(w["c"], pr_payload(w["repo"], sha="c" * 40, action="synchronize"), delivery="d-2")
    assert [r.status for r in reviews(db)] == ["superseded", "queued"]
    # a posted / running review of an older sha is never touched
    a, b = reviews(db)
    a.status, b.status = "posted", "running"
    db.commit()
    post_event(w["c"], pr_payload(w["repo"], sha=SHA2, action="synchronize"), delivery="d-3")
    assert [r.status for r in reviews(db)] == ["posted", "running", "queued"]


def test_review_lands_only_in_the_matching_orgs_repo(world):
    w = world
    post_event(w["c"], pr_payload(w["other"]))  # only `other` has auto review on
    revs = reviews(w["db"])
    assert [r.org_id for r in revs] == [w["other_org"].id]
    assert reviews(w["db"], w["org"]) == []


def test_approve_and_reject_follow_the_call(world, make_user, client_for, add_member):
    w = world
    db = w["db"]
    from app.models import Membership, Role

    owner_id = db.scalar(select(Membership.user_id).where(
        Membership.org_id == w["org"].id, Membership.role == Role.owner))
    from app.models import User
    owner = db.get(User, owner_id)
    oc = client_for(owner)
    enable(w)
    post_event(w["c"], pr_payload(w["repo"], sha=SHA1), delivery="d-1")
    (rev,) = reviews(db)
    a = pend(db, w["org"], args={"repo": "acme/app", "number": 5, "body": "one"})
    rev.status, rev.tool_call_id = "awaiting_approval", a.tool_call_id
    db.commit()
    r = oc.post(f"/orgs/{w['org'].id}/approvals/{a.tool_call_id}/approve")
    assert r.status_code == 200 and r.json()["status"] == "executed"
    assert reviews(db)[0].status == "posted"

    post_event(w["c"], pr_payload(w["repo"], sha=SHA2, action="synchronize"), delivery="d-2")
    rev2 = reviews(db)[1]
    b = pend(db, w["org"], args={"repo": "acme/app", "number": 5, "body": "two"})
    rev2.status, rev2.tool_call_id = "awaiting_approval", b.tool_call_id
    db.commit()
    r = oc.post(f"/orgs/{w['org'].id}/approvals/{b.tool_call_id}/reject", json={"reason": "no"})
    assert r.status_code == 200
    assert reviews(db)[1].status == "rejected"
