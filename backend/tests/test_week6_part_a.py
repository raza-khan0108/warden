"""Week 6 part A: periodic sweep, per-repo review cap, closed-PR retirement, worker re-check,
run_pr_review retry path. Offline (fake GitHub, no broker)."""
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select, update

from app.agents import pr_review as pr
from app.config import get_settings
from app.models import AuditLog, IngestionJob, PrReview, ToolCall
from app.services import approvals as appr
from app.services import jobs as jobs_svc
from app.services import pr_reviews as svc
from app.services.github_app import set_fake_github_data
from app.workers import tasks
from app.workers.celery_app import celery_app
from tests.gw_support import pend
from tests.pr_review_support import SHA1, SHA2, post_event, pr_payload, reviews
from tests.test_pr_review_agent import DIFF, GOOD, J, Scripted, world  # noqa: F401
from tests.test_pr_review_hardening import fresh, mk, touch

PAST = datetime.now(UTC) - timedelta(hours=1)
CALL_ARGS = {"repo": "acme/app", "number": 5, "body": "draft"}


@pytest.fixture
def env(db, make_user, make_org, make_repo, monkeypatch):
    org = make_org(make_user("o"))
    org_b = make_org(make_user("x"))
    repo = make_repo(org, "acme/app")
    repo_b = make_repo(org_b, "other/app")
    queued: list[tuple[str, str]] = []
    monkeypatch.setattr(tasks.run_pr_review, "delay", lambda o, r: queued.append((o, r)))
    return dict(db=db, org=org, org_b=org_b, repo=repo, repo_b=repo_b, queued=queued)


def expire_call(db, call_id, when=PAST):
    db.execute(update(ToolCall).where(ToolCall.id == call_id).values(expires_at=when))
    db.commit()


def audit_actions(db, org, action):
    db.commit()
    return list(db.scalars(select(AuditLog).where(AuditLog.org_id == org.id,
                                                  AuditLog.action == action)))


# ------------------------------------------------------------------ 1. periodic sweep

def test_beat_schedule_has_sweep_stuck():
    entry = celery_app.conf.beat_schedule["sweep-stuck"]
    assert entry["task"] == "warden.sweep_stuck"
    assert isinstance(entry["schedule"], float) and entry["schedule"] >= 60
    assert "warden.sweep_stuck" in celery_app.tasks


def test_sweep_handles_reviews_jobs_and_approvals(env):
    db, org, repo = env["db"], env["org"], env["repo"]
    stale = mk(db, org, repo, status="running", sha="1" * 40)
    touch(db, stale, datetime.now(UTC) - timedelta(hours=2))
    job = IngestionJob(org_id=org.id, repository_id=repo.id, kind="full", status="queued",
                       created_at=datetime.now(UTC) - timedelta(hours=5))
    db.add(job)
    db.commit()
    call = pend(db, org, args=dict(CALL_ARGS))
    awaiting = mk(db, org, repo, status="awaiting_approval", sha="2" * 40,
                  tool_call_id=call.tool_call_id)
    expire_call(db, call.tool_call_id)

    out = tasks.sweep_stuck()
    assert out == {"jobs": 1, "reviews": 1, "approvals": 1}
    got = fresh(db, PrReview, stale.id)
    assert got.status == "failed" and got.skip_reason == svc.REAP_REASON
    assert fresh(db, IngestionJob, job.id).status == "failed"
    assert fresh(db, ToolCall, call.tool_call_id).status == "expired"
    rev = fresh(db, PrReview, awaiting.id)
    assert rev.status == "failed" and rev.skip_reason == "approval expired"
    assert len(audit_actions(db, org, "approval.expired")) == 1

    # idempotent
    assert tasks.sweep_stuck() == {"jobs": 0, "reviews": 0, "approvals": 0}
    assert fresh(db, PrReview, awaiting.id).skip_reason == "approval expired"
    assert len(audit_actions(db, org, "approval.expired")) == 1


@pytest.mark.parametrize("broken", ["jobs", "reviews", "approvals"])
def test_sweep_one_failing_step_does_not_stop_others(env, monkeypatch, broken):
    db, org, repo = env["db"], env["org"], env["repo"]
    stale = mk(db, org, repo, status="running", sha="1" * 40)
    touch(db, stale, datetime.now(UTC) - timedelta(hours=2))
    db.add(IngestionJob(org_id=org.id, repository_id=repo.id, kind="full", status="queued",
                        created_at=datetime.now(UTC) - timedelta(hours=5)))
    db.commit()
    call = pend(db, org, args=dict(CALL_ARGS))
    expire_call(db, call.tool_call_id)

    def boom(*a, **k):
        raise RuntimeError("step down")

    target = {"jobs": (jobs_svc, "reap_stuck_jobs"),
              "reviews": (svc, "reap_stuck_reviews"),
              "approvals": (appr, "expire_stale")}[broken]
    monkeypatch.setattr(target[0], target[1], boom)
    out = tasks.sweep_stuck()
    assert out[broken] == "error"
    for name in {"jobs", "reviews", "approvals"} - {broken}:
        assert out[name] == 1
    assert fresh(db, PrReview, stale.id).status == ("running" if broken == "reviews" else "failed")
    assert fresh(db, ToolCall, call.tool_call_id).status == (
        "pending_approval" if broken == "approvals" else "expired")


def test_expire_stale_only_pending_past_deadline_and_audits(env):
    db, org, org_b = env["db"], env["org"], env["org_b"]
    old = pend(db, org, args=dict(CALL_ARGS)).tool_call_id
    fresh_call = pend(db, org, args={**CALL_ARGS, "number": 6}).tool_call_id
    approved = pend(db, org, args={**CALL_ARGS, "number": 7}).tool_call_id
    executed = pend(db, org, args={**CALL_ARGS, "number": 8}).tool_call_id
    other = pend(db, org_b, args={**CALL_ARGS, "repo": "other/app"}).tool_call_id
    for cid in (old, approved, executed, other):
        expire_call(db, cid)
    db.execute(update(ToolCall).where(ToolCall.id == approved).values(status="approved"))
    db.execute(update(ToolCall).where(ToolCall.id == executed).values(status="executed"))
    db.commit()

    out = appr.expire_stale(db)
    assert sorted(out) == sorted([(org.id, old), (org_b.id, other)])
    assert fresh(db, ToolCall, old).status == "expired"
    assert fresh(db, ToolCall, other).status == "expired"
    assert fresh(db, ToolCall, fresh_call).status == "pending_approval"
    assert fresh(db, ToolCall, approved).status == "approved"
    assert fresh(db, ToolCall, executed).status == "executed"
    la = audit_actions(db, org, "approval.expired")
    lb = audit_actions(db, org_b, "approval.expired")
    assert [a.meta["tool_call_id"] for a in la] == [str(old)]
    assert [a.meta["tool_call_id"] for a in lb] == [str(other)]
    assert appr.expire_stale(db) == []  # idempotent


def test_expire_stale_respects_now_argument(env):
    db, org = env["db"], env["org"]
    call = pend(db, org, args=dict(CALL_ARGS)).tool_call_id
    assert appr.expire_stale(db, now=PAST - timedelta(days=30)) == []
    assert fresh(db, ToolCall, call).status == "pending_approval"


# --------------------------------------------------------------- 2. per-repo review cap

def fill(env, n=3, repo=None, org=None, status="queued"):
    db = env["db"]
    return [mk(db, org or env["org"], repo or env["repo"], sha=str(i + 1) * 40, status=status,
               pr_number=100 + i) for i in range(n)]


def sub(env, pr_number, sha, trigger, repo=None, org=None):
    return svc.submit(env["db"], (org or env["org"]).id, repo or env["repo"], pr_number, sha,
                      trigger)


@pytest.mark.parametrize("status", ["queued", "running", "awaiting_approval"])
def test_manual_fourth_pr_over_cap_raises(env, status):
    fill(env, 3, status=status)
    with pytest.raises(svc.ReviewCapError):
        sub(env, 5, SHA1, "manual")
    assert len(reviews(env["db"], env["org"])) == 3 and env["queued"] == []


def test_webhook_fourth_pr_is_capped_and_stored_skipped(env):
    fill(env, 3)
    row, outcome = sub(env, 5, SHA1, "webhook")
    assert outcome == "capped" and row.status == "skipped"
    assert row.findings["meta"]["skip_code"] == "repo_cap"
    assert row.skip_reason == svc.REPO_CAP_REASON and row.trigger == "webhook"
    assert env["queued"] == []
    again, outcome2 = sub(env, 5, SHA1, "webhook")  # redelivery: same row, never enqueued
    assert again.id == row.id and outcome2 == "existing"


def test_new_sha_of_pr_with_open_review_is_not_capped(env):
    revs = fill(env, 3)
    new, outcome = sub(env, 100, SHA2, "manual")  # PR 100 already has an open review
    assert outcome == "created" and new.status == "queued"
    assert fresh(env["db"], PrReview, revs[0].id).status == "superseded"


def test_cap_is_per_repo_and_per_org(env, make_repo):
    fill(env, 3)
    other_repo = make_repo(env["org"], "acme/second")
    _, outcome = sub(env, 5, SHA1, "manual", repo=other_repo)
    assert outcome == "created"
    _, outcome = sub(env, 5, SHA1, "manual", repo=env["repo_b"], org=env["org_b"])
    assert outcome == "created"


@pytest.mark.parametrize("status", ["posted", "rejected", "skipped", "failed", "superseded"])
def test_decided_reviews_do_not_count(env, status):
    fill(env, 3, status=status)
    row, outcome = sub(env, 5, SHA1, "manual")
    assert outcome == "created" and row.status == "queued"


def test_cap_zero_disables(env, monkeypatch):
    monkeypatch.setattr(get_settings(), "max_pending_reviews_per_repo", 0)
    fill(env, 6)
    _, outcome = sub(env, 5, SHA1, "manual")
    assert outcome == "created"


def test_default_cap_is_three():
    assert get_settings().max_pending_reviews_per_repo == 3


def test_capped_skip_retryable_via_manual_once_space_frees(env):
    revs = fill(env, 3)
    capped, outcome = sub(env, 5, SHA1, "webhook")
    assert outcome == "capped"
    assert "repo_cap" in svc.TRANSIENT_SKIP_CODES and "auto_review_off" in svc.TRANSIENT_SKIP_CODES
    env["db"].execute(update(PrReview).where(PrReview.id == revs[0].id).values(status="posted"))
    env["db"].commit()  # space frees up
    row, outcome = sub(env, 5, SHA1, "manual")
    assert outcome == "requeued" and row.id == capped.id and row.status == "queued"
    assert env["queued"] == [(str(env["org"].id), str(capped.id))]


def test_capped_skip_manual_retry_while_still_full_is_refused(env):
    fill(env, 3)
    capped, _ = sub(env, 5, SHA1, "webhook")
    with pytest.raises(svc.ReviewCapError):
        sub(env, 5, SHA1, "manual")
    assert fresh(env["db"], PrReview, capped.id).status == "skipped"


@pytest.fixture
def api(gw, monkeypatch):
    calls: list = []
    monkeypatch.setattr(tasks.run_pr_review, "delay", lambda o, r: calls.append((o, r)))
    set_fake_github_data({"pulls": {"acme/app": [
        {"number": n, "title": "t", "state": "open", "head": {"sha": str(n) * 40}}
        for n in (1, 2, 3, 4)]}})
    gw.tasks = calls
    gw.url = lambda n, repo=None: (
        f"/orgs/{gw.org.id}/repos/{(repo or gw.repo).id}/pulls/{n}/review")
    return gw


def test_api_fourth_pr_returns_429_and_third_is_202(api):
    w = api
    for n in (1, 2, 3):
        assert w.c(w.owner).post(w.url(n)).status_code == 202
    r = w.c(w.owner).post(w.url(4))
    assert r.status_code == 429, r.text
    assert len(reviews(w.db, w.org)) == 3 and len(w.tasks) == 3
    assert w.c(w.member).post(w.url(1)).status_code == 200  # existing PR is not over the cap


def test_api_cap_wrong_org_and_non_member_forbidden(api, make_user):
    w = api
    for n in (1, 2, 3):
        w.c(w.owner).post(w.url(n))
    assert w.c(make_user("stranger")).post(w.url(4)).status_code in (403, 404)
    assert w.c(w.owner_b).post(w.url(4)).status_code in (403, 404)
    assert len(reviews(w.db, w.org)) == 3


# ---------------------------------------------------------------- 3. closed PR retirement

@pytest.fixture
def closed(gw, delays, client, monkeypatch):
    monkeypatch.setattr(tasks.run_pr_review, "delay", lambda o, r: None)
    return gw, client


def test_closed_event_retires_queued_and_awaiting_and_expires_call(closed):
    w, client = closed
    db, org, repo = w.db, w.org, w.repo
    call = pend(db, org, args=dict(CALL_ARGS))
    awaiting = mk(db, org, repo, status="awaiting_approval", sha="1" * 40,
                  tool_call_id=call.tool_call_id)
    queued = mk(db, org, repo, status="queued", sha="2" * 40)
    running = mk(db, org, repo, status="running", sha="3" * 40)
    other_pr = mk(db, org, repo, status="queued", sha="4" * 40, pr_number=9)
    assert repo.auto_review_prs is False  # works with auto review off
    r = post_event(client, pr_payload(repo, action="closed", state="closed"))
    assert r.status_code == 200
    for rev in (awaiting, queued):
        got = fresh(db, PrReview, rev.id)
        assert got.status == "superseded" and got.skip_reason == svc.CLOSED_REASON
    assert fresh(db, PrReview, running.id).status == "running"
    assert fresh(db, PrReview, other_pr.id).status == "queued"
    assert fresh(db, ToolCall, call.tool_call_id).status == "expired"
    assert w.c(w.owner).post(
        f"/orgs/{org.id}/approvals/{call.tool_call_id}/approve").status_code == 409


def test_closed_event_leaves_decided_reviews_alone(closed):
    w, client = closed
    posted = mk(w.db, w.org, w.repo, status="posted", sha="1" * 40)
    post_event(client, pr_payload(w.repo, action="closed", state="closed"))
    assert fresh(w.db, PrReview, posted.id).status == "posted"


def test_closed_event_other_org_untouched(closed):
    w, client = closed
    theirs = mk(w.db, w.org_b, w.repo_b, status="queued", sha="1" * 40)
    post_event(client, pr_payload(w.repo, action="closed", state="closed"))
    assert fresh(w.db, PrReview, theirs.id).status == "queued"


def test_closed_event_failure_does_not_fail_webhook(closed, monkeypatch):
    w, client = closed
    rev = mk(w.db, w.org, w.repo, status="queued", sha="1" * 40)

    def boom(*a, **k):
        raise RuntimeError("db hiccup")

    monkeypatch.setattr(svc, "retire_for_closed_pr", boom)
    r = post_event(client, pr_payload(w.repo, action="closed", state="closed"))
    assert r.status_code == 200
    assert fresh(w.db, PrReview, rev.id).status == "queued"


# ------------------------------------------------------------------ 4. worker re-check

def webhook_review(w, sha="a" * 40):
    r = PrReview(org_id=w["org"].id, repository_id=w["repo"].id, pr_number=5, head_sha=sha,
                 trigger="webhook")
    w["db"].add(r)
    w["db"].commit()
    return r


def n_tool_calls(w):
    w["db"].expire_all()
    return len(list(w["db"].scalars(select(ToolCall).where(ToolCall.org_id == w["org"].id))))


def test_webhook_review_with_auto_review_off_is_skipped_without_model_or_tools(world):  # noqa: F811
    w = world
    assert w["repo"].auto_review_prs is False
    p = w["script"](Scripted(J(GOOD)))
    out = pr.run_review(w["db"], w["org"].id, webhook_review(w).id)
    assert out.status == "skipped"
    assert out.findings["meta"]["skip_code"] == "auto_review_off"
    assert p.calls == [] and n_tool_calls(w) == 0


def test_webhook_review_with_auto_review_on_runs(world):  # noqa: F811
    w = world
    w["repo"].auto_review_prs = True
    w["db"].commit()
    w["script"](Scripted(J(GOOD)))
    out = pr.run_review(w["db"], w["org"].id, webhook_review(w).id)
    assert out.status == "awaiting_approval"


def test_manual_review_ignores_auto_review_flag(world):  # noqa: F811
    w = world
    assert w["repo"].auto_review_prs is False
    w["script"](Scripted(J(GOOD)))
    out = pr.run_review(w["db"], w["org"].id, w["review"]().id)
    assert out.status == "awaiting_approval" and out.tool_call_id is not None


def test_webhook_review_of_closed_pr_is_skipped_without_model_call(world):  # noqa: F811
    w = world
    w["repo"].auto_review_prs = True
    w["db"].commit()
    set_fake_github_data({
        "pulls": {"acme/app": [{"number": 5, "title": "t", "body": "", "state": "closed"}]},
        "diffs": {"acme/app#5": DIFF},
    })
    p = w["script"](Scripted(J(GOOD)))
    out = pr.run_review(w["db"], w["org"].id, webhook_review(w).id)
    assert out.status == "skipped"
    assert out.findings["meta"]["skip_code"] == "pr_closed"
    assert p.calls == []
    writes = [c for c in w["db"].scalars(select(ToolCall)) if c.risk == "write"]
    assert writes == []


def test_manual_review_of_closed_pr_still_runs(world):  # noqa: F811
    w = world
    set_fake_github_data({
        "pulls": {"acme/app": [{"number": 5, "title": "t", "body": "", "state": "closed"}]},
        "diffs": {"acme/app#5": DIFF},
    })
    w["script"](Scripted(J(GOOD)))
    assert pr.run_review(w["db"], w["org"].id, w["review"]().id).status == "awaiting_approval"


def test_token_budget_skip_code_is_stored_in_meta(world, monkeypatch):  # noqa: F811
    w = world
    from app.services import llm_store
    llm_store.add_usage(w["db"], w["org"].id, 5, 5)
    monkeypatch.setattr(get_settings(), "org_daily_token_budget", 1)
    w["script"](Scripted(J(GOOD)))
    out = pr.run_review(w["db"], w["org"].id, w["review"]().id)
    assert out.status == "skipped" and out.findings["meta"]["skip_code"] == "token_budget_exceeded"


def test_no_provider_skip_code_is_stored_in_meta(world, monkeypatch):  # noqa: F811
    from app.services.llm_limits import LimitManager
    from app.services.llm_router import LLMRouter
    w = world
    monkeypatch.setattr(pr, "build_router", lambda: LLMRouter([], limits=LimitManager()))
    out = pr.run_review(w["db"], w["org"].id, w["review"]().id)
    assert out.status == "skipped" and out.findings["meta"]["skip_code"] == "no_provider"


# ------------------------------------------------------------ 5. run_pr_review retry path

class RetryCalled(Exception):
    pass


@pytest.fixture
def task_ctx(monkeypatch):
    seen = {}

    def fake_retry(countdown=None, exc=None, **kw):
        seen.update(countdown=countdown, exc=exc)
        raise RetryCalled()

    monkeypatch.setattr(tasks.run_pr_review, "retry", fake_retry)

    def call(retries):
        tasks.run_pr_review.push_request(retries=retries)
        try:
            return tasks.run_pr_review.run("00000000-0000-0000-0000-000000000001",
                                           "00000000-0000-0000-0000-000000000002")
        finally:
            tasks.run_pr_review.pop_request()

    return call, seen


def test_run_pr_review_normal_return_reports_status(task_ctx, monkeypatch):
    call, _ = task_ctx
    monkeypatch.setattr(tasks, "process_review", lambda o, r: "awaiting_approval")
    assert call(0) == {"status": "awaiting_approval"}


@pytest.mark.parametrize("retries", [0, 1, 2])
def test_run_pr_review_transient_error_retries_with_backoff(task_ctx, monkeypatch, retries):
    call, seen = task_ctx

    def down(o, r):
        raise tasks.TransientReviewError("db down")

    monkeypatch.setattr(tasks, "process_review", down)
    with pytest.raises(RetryCalled):
        call(retries)
    base = 5 * 2 ** retries  # backoff_seconds(retries + 1): 5, 10, 20 plus up to 25% jitter
    assert base <= seen["countdown"] <= base * 1.25
    assert isinstance(seen["exc"], tasks.TransientReviewError)


def test_run_pr_review_gives_up_after_max_retries_without_raising(task_ctx, monkeypatch):
    call, seen = task_ctx

    def down(o, r):
        raise tasks.TransientReviewError("db down")

    monkeypatch.setattr(tasks, "process_review", down)
    assert tasks.run_pr_review.max_retries == 3
    assert call(3) == {"status": "gave-up"}
    assert seen == {}  # no further retry scheduled
