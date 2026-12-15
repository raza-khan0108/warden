"""Regression tests for PR review hardening: reaper, decision sync, event ordering, markdown
injection, skip retry, orphan drafts, worker failure handling, migration 0017. Offline."""
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import inspect, select, update
from sqlalchemy.exc import OperationalError

from app.agents import pr_review as pr
from app.db import engine
from app.models import AgentRun, PrReview, ToolCall
from app.services import pr_reviews as svc
from app.workers import tasks
from tests.gw_support import pend
from tests.pr_review_support import SHA1, SHA2, post_event, pr_payload, reviews
from tests.test_pr_review_agent import GOOD, J, Scripted, world  # noqa: F401 - fixture reuse

T0 = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)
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


def mk(db, org, repo, sha=SHA1, status="queued", pr_number=5, **kw):
    r = PrReview(org_id=org.id, repository_id=repo.id, pr_number=pr_number, head_sha=sha,
                 trigger="manual", status=status, **kw)
    db.add(r)
    db.commit()
    return r


def touch(db, review, when):
    """Set updated_at explicitly (a Core update with the column set bypasses onupdate)."""
    db.execute(update(PrReview).where(PrReview.id == review.id).values(updated_at=when))
    db.commit()


def fresh(db, model, id_):
    db.expire_all()
    return db.get(model, id_)


def mkrun(db, org, repo, review_id=None, status="running"):
    run = AgentRun(org_id=org.id, repository_id=repo.id, agent_name=pr.AGENT_NAME,
                   trigger="manual", status=status, started_at=datetime.now(UTC), steps=0,
                   state={}, input={"review_id": str(review_id)} if review_id else {})
    db.add(run)
    db.commit()
    return run


# ---------------------------------------------------------------- 1. reaper

def test_reaper_fails_stale_running_review_and_its_run(env):
    db = env["db"]
    run = mkrun(db, env["org"], env["repo"])
    rev = mk(db, env["org"], env["repo"], status="running", agent_run_id=run.id)
    touch(db, rev, datetime.now(UTC) - timedelta(hours=2))
    assert svc.reap_stuck_reviews(db, timeout_seconds=60, org_id=env["org"].id) == [rev.id]
    got = fresh(db, PrReview, rev.id)
    assert got.status == "failed" and got.skip_reason == svc.REAP_REASON
    arun = fresh(db, AgentRun, run.id)
    assert arun.status == "failed" and arun.finished_at is not None
    # idempotent
    assert svc.reap_stuck_reviews(db, timeout_seconds=60, org_id=env["org"].id) == []


def test_reaper_leaves_fresh_running_untouched(env):
    db = env["db"]
    run = mkrun(db, env["org"], env["repo"])
    rev = mk(db, env["org"], env["repo"], status="running", agent_run_id=run.id)
    assert svc.reap_stuck_reviews(db, timeout_seconds=3600, org_id=env["org"].id) == []
    assert fresh(db, PrReview, rev.id).status == "running"
    assert fresh(db, AgentRun, run.id).status == "running"


def test_reaper_ignores_non_running_statuses(env):
    db = env["db"]
    revs = [mk(db, env["org"], env["repo"], sha=str(i) * 40, status=s)
            for i, s in enumerate(["queued", "awaiting_approval", "failed"])]
    for r in revs:
        touch(db, r, T0)
    assert svc.reap_stuck_reviews(db, timeout_seconds=1) == []
    assert [fresh(db, PrReview, r.id).status for r in revs] == [
        "queued", "awaiting_approval", "failed"]


def test_reaper_is_org_scoped_and_none_sweeps_all(env):
    db = env["db"]
    a = mk(db, env["org"], env["repo"], status="running")
    b = mk(db, env["org_b"], env["repo_b"], status="running")
    touch(db, a, T0)
    touch(db, b, T0)
    assert svc.reap_stuck_reviews(db, timeout_seconds=60, org_id=env["org"].id) == [a.id]
    assert fresh(db, PrReview, a.id).status == "failed"
    assert fresh(db, PrReview, b.id).status == "running"  # other org untouched
    assert svc.reap_stuck_reviews(db, timeout_seconds=60) == [b.id]  # None sweeps every org
    assert fresh(db, PrReview, b.id).status == "failed"


def test_reaper_respects_now_argument(env):
    db = env["db"]
    rev = mk(db, env["org"], env["repo"], status="running")
    soon = datetime.now(UTC) + timedelta(hours=3)
    assert svc.reap_stuck_reviews(db, now=soon, timeout_seconds=60, org_id=env["org"].id) == [
        rev.id]


def test_manual_submit_requeues_stale_running_row(env):
    db = env["db"]
    rev = mk(db, env["org"], env["repo"], status="running")
    touch(db, rev, datetime.now(UTC) - timedelta(days=1))
    got, outcome = svc.submit(db, env["org"].id, env["repo"], 5, SHA1, "manual")
    assert outcome == "requeued" and got.id == rev.id and got.status == "queued"
    assert got.skip_reason is None
    assert env["queued"] == [(str(env["org"].id), str(rev.id))]


def test_manual_submit_leaves_fresh_running_and_webhook_never_reaps(env):
    db = env["db"]
    rev = mk(db, env["org"], env["repo"], status="running")
    _, outcome = svc.submit(db, env["org"].id, env["repo"], 5, SHA1, "manual")
    assert outcome == "existing" and fresh(db, PrReview, rev.id).status == "running"
    touch(db, rev, T0)
    _, outcome = svc.submit(db, env["org"].id, env["repo"], 5, SHA1, "webhook")
    assert outcome == "existing" and fresh(db, PrReview, rev.id).status == "running"
    assert env["queued"] == []


# ------------------------------------------------- 2. mark_decided / review_out

@pytest.mark.parametrize("call_status,review_status,reason", [
    ("expired", "failed", "approval expired"),
    ("failed", "failed", svc.POST_FAILED_REASON),
    ("executed", "posted", None),
    ("rejected", "rejected", None),
])
def test_mark_decided_and_review_out_map_call_status(env, call_status, review_status, reason):
    db = env["db"]
    call = pend(db, env["org"], args=dict(CALL_ARGS))
    rev = mk(db, env["org"], env["repo"], status="awaiting_approval",
             tool_call_id=call.tool_call_id)
    db.execute(update(ToolCall).where(ToolCall.id == call.tool_call_id)
               .values(status=call_status))
    db.commit()
    # before the sync ran: the API view already shows the mapped status
    out = svc.review_outs(db, env["org"].id, [fresh(db, PrReview, rev.id)])[0]
    assert out["status"] == review_status and out["skip_reason"] == reason
    assert fresh(db, PrReview, rev.id).status == "awaiting_approval"  # stored row not yet synced
    got = svc.mark_decided(db, env["org"].id, call.tool_call_id)
    assert got.status == review_status and got.skip_reason == reason


def test_mark_decided_ignores_live_call_wrong_org_and_missing(env):
    db = env["db"]
    call = pend(db, env["org"], args=dict(CALL_ARGS))
    rev = mk(db, env["org"], env["repo"], status="awaiting_approval",
             tool_call_id=call.tool_call_id)
    assert svc.mark_decided(db, env["org"].id, call.tool_call_id) is None  # still pending
    assert svc.mark_decided(db, env["org_b"].id, call.tool_call_id) is None
    assert svc.mark_decided(db, env["org"].id, uuid.uuid4()) is None
    out = svc.review_outs(db, env["org"].id, [fresh(db, PrReview, rev.id)])[0]
    assert out["status"] == "awaiting_approval"
    assert fresh(db, PrReview, rev.id).status == "awaiting_approval"


def test_review_out_does_not_remap_non_awaiting_review(env):
    db = env["db"]
    rev = mk(db, env["org"], env["repo"], status="posted")
    assert svc.review_out(rev, "expired")["status"] == "posted"


# --------------------------------------------------- 3. pr_updated_at ordering

def test_late_event_for_older_sha_is_stored_superseded_not_enqueued(env):
    db = env["db"]
    new, created = svc.submit(db, env["org"].id, env["repo"], 5, SHA2, "webhook",
                              T0 + timedelta(minutes=5))
    assert created == "created"
    old, outcome = svc.submit(db, env["org"].id, env["repo"], 5, SHA1, "webhook", T0)
    assert outcome == "existing"
    assert old.status == "superseded" and old.skip_reason == svc.STALE_EVENT_REASON
    assert fresh(db, PrReview, new.id).status == "queued"  # retired nothing
    assert env["queued"] == [(str(env["org"].id), str(new.id))]  # only the newer one


def test_late_event_does_not_retire_newer_awaiting_draft(env):
    db = env["db"]
    call = pend(db, env["org"], args=dict(CALL_ARGS))
    newer = mk(db, env["org"], env["repo"], sha=SHA2, status="awaiting_approval",
               tool_call_id=call.tool_call_id, pr_updated_at=T0 + timedelta(hours=1))
    svc.submit(db, env["org"].id, env["repo"], 5, SHA1, "webhook", T0)
    assert fresh(db, PrReview, newer.id).status == "awaiting_approval"
    assert fresh(db, ToolCall, call.tool_call_id).status == "pending_approval"


def test_newer_event_retires_older_queued_and_awaiting_drafts(env):
    db = env["db"]
    call = pend(db, env["org"], args=dict(CALL_ARGS))
    awaiting = mk(db, env["org"], env["repo"], sha="1" * 40, status="awaiting_approval",
                  tool_call_id=call.tool_call_id, pr_updated_at=T0)
    queued = mk(db, env["org"], env["repo"], sha="2" * 40, status="queued", pr_updated_at=T0)
    running = mk(db, env["org"], env["repo"], sha="3" * 40, status="running", pr_updated_at=T0)
    new, outcome = svc.submit(db, env["org"].id, env["repo"], 5, SHA2, "webhook",
                              T0 + timedelta(minutes=1))
    assert outcome == "created" and new.status == "queued"
    assert fresh(db, PrReview, awaiting.id).status == "superseded"
    assert fresh(db, PrReview, queued.id).status == "superseded"
    assert fresh(db, PrReview, running.id).status == "running"
    assert fresh(db, ToolCall, call.tool_call_id).status == "expired"


def test_retire_is_scoped_to_same_pr_and_repo(env):
    db = env["db"]
    other_pr = mk(db, env["org"], env["repo"], sha="4" * 40, pr_number=6, pr_updated_at=T0)
    svc.submit(db, env["org"].id, env["repo"], 5, SHA2, "webhook", T0 + timedelta(minutes=1))
    assert fresh(db, PrReview, other_pr.id).status == "queued"


def test_event_without_timestamp_retires_older_rows(env):
    db = env["db"]
    old = mk(db, env["org"], env["repo"], sha="1" * 40, pr_updated_at=T0)
    svc.submit(db, env["org"].id, env["repo"], 5, SHA2, "manual", None)
    assert fresh(db, PrReview, old.id).status == "superseded"


def test_webhook_passes_pr_updated_at(env, client):
    env["repo"].auto_review_prs = True
    env["db"].commit()
    p = pr_payload(env["repo"])
    p["pull_request"]["updated_at"] = "2026-03-04T05:06:07Z"
    post_event(client, p)
    (rev,) = reviews(env["db"], env["org"])
    assert rev.pr_updated_at == datetime(2026, 3, 4, 5, 6, 7, tzinfo=UTC)
    # late event for an older sha via the webhook: stored superseded, not enqueued
    p2 = pr_payload(env["repo"], sha=SHA2, action="synchronize")
    p2["pull_request"]["updated_at"] = "2026-03-04T05:00:00Z"
    post_event(client, p2, delivery="d-2")
    revs = {r.head_sha: r for r in reviews(env["db"], env["org"])}
    assert revs[SHA2].status == "superseded" and revs[SHA1].status == "queued"
    assert len(env["queued"]) == 1


@pytest.mark.parametrize("value,expected", [
    ("2026-01-02T03:04:05Z", datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)),
    ("2026-01-02T03:04:05+00:00", datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)),
    ("2026-01-02T03:04:05", datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)),
    ("not a date", None), ("", None), (None, None), (12345, None), ({"a": 1}, None),
])
def test_parse_github_time(value, expected):
    assert svc.parse_github_time(value) == expected


def test_parse_github_time_result_is_always_aware():
    assert svc.parse_github_time("2026-01-02T03:04:05").tzinfo is not None


# ------------------------------------------------------- 4. markdown injection

def f(**kw):
    base = {"severity": "high", "category": "bug", "path": "app/main.py", "line": 2,
            "title": "t", "detail": "d"}
    return {**base, **kw}


import re as _re  # noqa: E402

_LIVE_LINK = _re.compile(r"(?<!\\)\]\(")  # an unescaped "](" would be a live markdown link


def test_md_keeps_code_spans_and_escapes_stray_backticks():
    out = pr._md("The `average` function divides by `len(values)` and a stray ` tick")
    assert out.startswith("The `average` function divides by `len(values)` and a stray ")
    assert out.endswith("\\` tick")  # the unpaired backtick is escaped, not left to open a span
    fence = pr._md("```block```")
    assert "```" not in fence  # a raw fence is never emitted
    multi = pr._md("`a\nb`")
    assert "`a\nb`" not in multi  # a span never crosses a line break


def test_md_neutralises_links_images_issue_refs_code_mentions_html():
    out = pr._md("[x](http://evil) ![](img) #123 `rm -rf` @org/team <script>alert(1)</script>")
    assert not _LIVE_LINK.search(out) and "![" not in out.replace("!\\[", "")
    assert "\\[x\\]" in out and "!\\[\\]" in out
    assert "\\#123" in out
    assert "`rm -rf`" in out  # a clean single-line code span is kept so it renders as code
    assert "@org" not in out and "@\u200borg/team" in out
    assert "<" not in out and ">" not in out and "&lt;script&gt;" in out


def test_md_strips_control_chars_but_keeps_newline():
    out = pr._md("a\x00b\x1b[31mc\x7fd\ne")
    assert "\x00" not in out and "\x1b" not in out and "\x7f" not in out
    assert "\n" in out


def test_render_body_with_hostile_text_has_no_live_markdown():
    body = pr.render_body([f(title="[x](http://evil)", detail="![](img) #123 `c` @org/team "
                             "<script>x</script>\x00")], SHA1)
    assert not _LIVE_LINK.search(body) and "![](" not in body
    assert "\x00" not in body and "<script>" not in body
    assert "@org" not in body.replace("@\u200b", "")
    assert "\n#123" not in body and " #123" not in body.replace("\\#123", "")


def test_cite_hostile_path_cannot_break_out():
    path = "a`b[c](http://evil)@org/x<y>\x00z.py"
    cite = pr._cite(f(path=path), SHA1)
    assert "`" not in cite and "](" not in cite.split("@aaaaaaa")[0]
    assert "@org" not in cite and "<" not in cite and "\x00" not in cite
    nolines = pr._cite(f(path=path, line=None), SHA1)
    assert nolines.startswith("`") and nolines.endswith("`") and nolines.count("`") == 2
    assert "[" not in nolines and "@" not in nolines


def test_cite_format_for_clean_paths_unchanged():
    assert pr._cite(f(), "abcdef0123456") == "[app/main.py@abcdef0:2-2]"
    assert pr._cite(f(line=None), SHA1) == "`app/main.py`"
    assert "[app/main.py@aaaaaaa:2-2]" in pr.render_body([f()], SHA1)


# --------------------------------------------------------- 5. skipped retry

@pytest.mark.parametrize("code,requeued", [
    ("token_budget_exceeded", True), ("no_provider", True), ("no_issues", False), (None, False),
])
def test_manual_submit_requeues_only_transient_skips(env, code, requeued):
    db = env["db"]
    meta = {"skip_code": code} if code else {}
    rev = mk(db, env["org"], env["repo"], status="skipped", skip_reason="x",
             findings={"findings": [], "meta": meta})
    got, outcome = svc.submit(db, env["org"].id, env["repo"], 5, SHA1, "manual")
    assert (outcome == "requeued") is requeued
    assert got.status == ("queued" if requeued else "skipped")
    assert len(env["queued"]) == (1 if requeued else 0)
    assert fresh(db, PrReview, rev.id).status == got.status


def test_webhook_never_requeues_a_transient_skip(env):
    db = env["db"]
    rev = mk(db, env["org"], env["repo"], status="skipped", skip_reason="x",
             findings={"findings": [], "meta": {"skip_code": "no_provider"}})
    _, outcome = svc.submit(db, env["org"].id, env["repo"], 5, SHA1, "webhook")
    assert outcome == "existing" and fresh(db, PrReview, rev.id).status == "skipped"
    assert env["queued"] == []


def test_requeue_skipped_transient_is_org_scoped(env):
    db = env["db"]
    rev = mk(db, env["org"], env["repo"], status="skipped",
             findings={"findings": [], "meta": {"skip_code": "no_provider"}})
    assert svc.requeue_skipped_transient(db, env["org_b"].id, rev.id) is False
    assert svc.requeue_skipped_transient(db, env["org"].id, rev.id) is True
    assert svc.requeue_skipped_transient(db, env["org"].id, rev.id) is False  # already queued


def test_no_issues_found_run_stays_final_through_submit(world, monkeypatch):  # noqa: F811
    w = world
    w["script"](Scripted(J({"findings": []})))
    rev = w["review"]()
    r = pr.run_review(w["db"], w["org"].id, rev.id)
    assert r.status == "skipped" and r.skip_reason == "no issues found"
    from app.workers import tasks as t
    monkeypatch.setattr(t.run_pr_review, "delay", lambda *a: None)
    _, outcome = svc.submit(w["db"], w["org"].id, w["repo"], 5, "a" * 40, "manual")
    assert outcome == "existing"
    assert fresh(w["db"], PrReview, rev.id).status == "skipped"


# ------------------------------------------------------------- 6. orphan draft

def test_rerun_supersedes_orphan_pending_draft_leaves_one_pending(world):  # noqa: F811
    w = world
    db, org = w["db"], w["org"]
    rev = w["review"]()
    old_run = mkrun(db, org, w["repo"], review_id=rev.id, status="failed")
    orphan = pend(db, org, args={"repo": "acme/app", "number": 5, "body": "orphan"},
                  run_id=old_run.id)
    assert orphan.status == "pending_approval"
    rev.status, rev.skip_reason = "failed", "crashed before saving the draft"
    db.commit()  # review does NOT point at the orphan
    assert rev.tool_call_id is None

    w["script"](Scripted(J(GOOD)))
    out = pr.run_review(db, org.id, rev.id)
    assert out.status == "awaiting_approval" and out.tool_call_id != orphan.tool_call_id
    db.expire_all()
    assert db.get(ToolCall, orphan.tool_call_id).status == "expired"
    pending = list(db.scalars(select(ToolCall).where(
        ToolCall.org_id == org.id, ToolCall.status == "pending_approval")))
    assert [c.id for c in pending] == [out.tool_call_id]


def test_orphan_cleanup_ignores_other_reviews_and_orgs(world):  # noqa: F811
    w = world
    db, org = w["db"], w["org"]
    rev = w["review"]()
    other = w["review"](sha="c" * 40)
    other_run = mkrun(db, org, w["repo"], review_id=other.id, status="failed")
    keep = pend(db, org, args={"repo": "acme/app", "number": 5, "body": "other review"},
                run_id=other_run.id)
    w["script"](Scripted(J(GOOD)))
    pr.run_review(db, org.id, rev.id)
    db.expire_all()
    assert db.get(ToolCall, keep.tool_call_id).status == "pending_approval"


# ------------------------------------------------------------ 7. worker task

def test_process_review_unexpected_exception_marks_failed_redacted(env, monkeypatch):
    db = env["db"]
    rev = mk(db, env["org"], env["repo"], status="running")
    token = "ghp_" + "a" * 36

    def boom(*a, **k):
        raise RuntimeError(f"kaboom {token}")

    monkeypatch.setattr(pr, "run_review", boom)
    assert tasks.process_review(env["org"].id, rev.id) == "failed"
    got = fresh(db, PrReview, rev.id)
    assert got.status == "failed" and token not in (got.skip_reason or "")
    assert got.skip_reason


def test_process_review_crash_does_not_touch_decided_or_other_org(env, monkeypatch):
    db = env["db"]
    done = mk(db, env["org"], env["repo"], status="posted")
    other = mk(db, env["org_b"], env["repo_b"], status="running")
    monkeypatch.setattr(pr, "run_review", lambda *a, **k: (_ for _ in ()).throw(ValueError("x")))
    assert tasks.process_review(env["org"].id, done.id) == "failed"
    assert fresh(db, PrReview, done.id).status == "posted"
    assert tasks.process_review(env["org"].id, other.id) == "failed"
    assert fresh(db, PrReview, other.id).status == "running"  # wrong org: not modified


def test_process_review_operational_error_is_transient(env, monkeypatch):
    db = env["db"]
    rev = mk(db, env["org"], env["repo"], status="queued")

    def down(*a, **k):
        raise OperationalError("SELECT 1", {}, Exception("connection refused"))

    monkeypatch.setattr(pr, "run_review", down)
    with pytest.raises(tasks.TransientReviewError):
        tasks.process_review(env["org"].id, rev.id)
    assert fresh(db, PrReview, rev.id).status == "queued"  # left for the retry


def test_process_review_missing_review_returns_missing(env):
    assert tasks.process_review(env["org"].id, uuid.uuid4()) == "missing"
    assert tasks.process_review(env["org_b"].id, uuid.uuid4()) == "missing"


# ---------------------------------------------------------- 8. migration 0017

def test_0017_column_and_indexes_exist(migrated):
    insp = inspect(engine)
    cols = {c["name"]: c for c in insp.get_columns("pr_reviews")}
    assert "pr_updated_at" in cols and cols["pr_updated_at"]["nullable"] is True
    idx = {i["name"]: i["column_names"] for i in insp.get_indexes("pr_reviews")}
    assert idx["ix_pr_reviews_tool_call_id"] == ["tool_call_id"]
    assert idx["ix_pr_reviews_org_status"] == ["org_id", "status"]

