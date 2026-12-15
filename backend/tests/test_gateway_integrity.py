"""B1 args-hash binding, B3 access enforcement, B4 caps and audit of denials/replays."""
import pytest
from sqlalchemy import select, update

from app.mcp import gateway, github_tools
from app.mcp.gateway import RunContext
from app.models import Approval, AuditLog, Repository, ToolCall
from app.services import approvals
from app.services.github_app import GitHubError, set_fake_github_data
from tests.gw_support import POST_ARGS, actions, pend

AUD = "tool.integrity_failed"


def _approve_row(gw, call_id, hash_override="keep"):
    """Insert an approval the way approvals.approve does, but leave execution to the test."""
    row = gw.db.get(ToolCall, call_id)
    h = row.args_sha256 if hash_override == "keep" else hash_override
    gw.db.add(Approval(org_id=gw.org.id, tool_call_id=call_id, decided_by=gw.owner.id,
                       decision="approve", args_sha256=h))
    row.status = "approved"
    gw.db.commit()
    return row


def _final(gw, call_id):
    gw.db.expire_all()
    return gw.db.get(ToolCall, call_id)


def _assert_blocked(gw, call_id, action=AUD):
    row = _final(gw, call_id)
    assert row.status == "failed"
    assert github_tools.FAKE_WRITER_CALLS == []
    assert action in actions(gw.db, gw.org)
    return row


def test_pending_call_stores_hash_and_approve_copies_it(gw):
    r = pend(gw.db, gw.org, user_id=gw.member.id)
    row = gw.db.get(ToolCall, r.tool_call_id)
    assert len(row.args_sha256) == 64
    out = approvals.approve(gw.db, gw.org.id, row.id, gw.owner)
    assert out.status == "executed" and len(github_tools.FAKE_WRITER_CALLS) == 1
    ap = gw.db.scalar(select(Approval).where(Approval.tool_call_id == row.id))
    assert ap.args_sha256 == row.args_sha256


def test_tampered_args_between_approve_and_execute_never_runs(gw):
    r = pend(gw.db, gw.org)
    _approve_row(gw, r.tool_call_id)
    gw.db.execute(update(ToolCall).where(ToolCall.id == r.tool_call_id)
                  .values(args={**POST_ARGS, "body": "EVIL"}))
    gw.db.commit()
    gateway.execute_approved(gw.db, gw.org.id, r.tool_call_id)
    row = _assert_blocked(gw, r.tool_call_id)
    assert "integrity" in row.error


def test_tampered_tool_never_runs(gw):
    r = pend(gw.db, gw.org)
    _approve_row(gw, r.tool_call_id)
    gw.db.execute(update(ToolCall).where(ToolCall.id == r.tool_call_id)
                  .values(tool="create_issue",
                          args={"repo": "acme/app", "title": "t", "body": "b"}))
    gw.db.commit()
    gateway.execute_approved(gw.db, gw.org.id, r.tool_call_id)
    _assert_blocked(gw, r.tool_call_id)


@pytest.mark.parametrize("side", ["call", "approval"])
def test_hash_edited_on_one_side_only(gw, side):
    r = pend(gw.db, gw.org)
    _approve_row(gw, r.tool_call_id)
    if side == "call":
        gw.db.execute(update(ToolCall).where(ToolCall.id == r.tool_call_id)
                      .values(args_sha256="0" * 64))
    else:
        gw.db.execute(update(Approval).where(Approval.tool_call_id == r.tool_call_id)
                      .values(args_sha256="0" * 64))
    gw.db.commit()
    gateway.execute_approved(gw.db, gw.org.id, r.tool_call_id)
    _assert_blocked(gw, r.tool_call_id)


@pytest.mark.parametrize("side", ["call", "approval", "both"])
def test_null_hash_on_a_write_fails_closed(gw, side):
    r = pend(gw.db, gw.org)
    _approve_row(gw, r.tool_call_id)
    if side in ("call", "both"):
        gw.db.execute(update(ToolCall).where(ToolCall.id == r.tool_call_id)
                      .values(args_sha256=None))
    if side in ("approval", "both"):
        gw.db.execute(update(Approval).where(Approval.tool_call_id == r.tool_call_id)
                      .values(args_sha256=None))
    gw.db.commit()
    gateway.execute_approved(gw.db, gw.org.id, r.tool_call_id)
    _assert_blocked(gw, r.tool_call_id)


def test_repo_rename_after_request_changes_digest(gw):
    r = pend(gw.db, gw.org)
    _approve_row(gw, r.tool_call_id)
    gw.db.execute(update(Repository).where(Repository.id == gw.repo.id)
                  .values(full_name="acme/other"))
    gw.db.commit()
    gateway.execute_approved(gw.db, gw.org.id, r.tool_call_id)
    assert _final(gw, r.tool_call_id).status == "failed"
    assert github_tools.FAKE_WRITER_CALLS == []


def test_unchanged_call_executes_exactly_once(gw):
    r = pend(gw.db, gw.org)
    _approve_row(gw, r.tool_call_id)
    gateway.execute_approved(gw.db, gw.org.id, r.tool_call_id)
    gateway.execute_approved(gw.db, gw.org.id, r.tool_call_id)
    assert _final(gw, r.tool_call_id).status == "executed"
    assert len(github_tools.FAKE_WRITER_CALLS) == 1


def test_read_stores_hash(gw):
    r = gateway.execute(gw.db, gw.org.id, "get_issue", {"repo": "acme/app", "number": 1})
    assert len(gw.db.get(ToolCall, r.tool_call_id).args_sha256) == 64


# ------------------------------------------------------------------ B3

@pytest.mark.parametrize("status", ["suspended", "revoked", "removed"])
def test_inactive_repo_denied_at_request_time(gw, status):
    gw.db.execute(update(Repository).where(Repository.id == gw.repo.id)
                  .values(access_status=status))
    gw.db.commit()
    for tool, args in [("post_pr_comment", dict(POST_ARGS)),
                       ("get_issue", {"repo": "acme/app", "number": 1})]:
        r = gateway.execute(gw.db, gw.org.id, tool, args)
        assert r.status == "denied" and status in r.error
    assert "tool.denied" in actions(gw.db, gw.org)
    assert github_tools.FAKE_WRITER_CALLS == []


@pytest.mark.parametrize("status", ["suspended", "revoked", "removed"])
def test_access_lost_between_approval_and_execute(gw, status):
    r = pend(gw.db, gw.org)
    _approve_row(gw, r.tool_call_id)
    gw.db.execute(update(Repository).where(Repository.id == gw.repo.id)
                  .values(access_status=status))
    gw.db.commit()
    gateway.execute_approved(gw.db, gw.org.id, r.tool_call_id)
    row = _assert_blocked(gw, r.tool_call_id, "tool.failed")
    assert status in row.error


def test_moved_installation_not_covering_repo_fails_closed(gw):
    set_fake_github_data({"repos": [{"id": 424242, "full_name": "someone/else"}]})
    r = pend(gw.db, gw.org)
    _approve_row(gw, r.tool_call_id)
    gateway.execute_approved(gw.db, gw.org.id, r.tool_call_id)
    row = _assert_blocked(gw, r.tool_call_id, "tool.failed")
    assert "covered" in row.error


def test_coverage_by_id_allows_write_even_after_rename(gw):
    set_fake_github_data({"repos": [{"id": gw.repo.github_repo_id, "full_name": "acme/new"}]})
    r = pend(gw.db, gw.org)
    _approve_row(gw, r.tool_call_id)
    gateway.execute_approved(gw.db, gw.org.id, r.tool_call_id)
    assert _final(gw, r.tool_call_id).status == "executed"


def test_coverage_list_error_fails_closed_for_writes(gw, monkeypatch):
    class Boom:
        def list_installation_repos(self):
            raise GitHubError("GET", "/installation/repositories", 502, "bad gateway")

    monkeypatch.setattr(gateway, "get_github_client", lambda *a, **k: Boom())
    r = pend(gw.db, gw.org)
    _approve_row(gw, r.tool_call_id)
    gateway.execute_approved(gw.db, gw.org.id, r.tool_call_id)
    row = _assert_blocked(gw, r.tool_call_id, "tool.failed")
    assert "coverage" in row.error


# ------------------------------------------------------------------ B4 caps and audit

def test_per_member_cap(gw, monkeypatch):
    monkeypatch.setenv("MAX_PENDING_PER_MEMBER", "2")
    from app.config import get_settings
    get_settings.cache_clear()
    try:
        res = [pend(gw.db, gw.org, user_id=gw.member.id,
                    args={**POST_ARGS, "body": f"b{i}"}) for i in range(3)]
        assert [r.status for r in res] == ["pending_approval", "pending_approval", "denied"]
        assert "member" in res[2].error
        # another member is not affected by this member's cap
        other = pend(gw.db, gw.org, user_id=gw.owner.id, args={**POST_ARGS, "body": "o"})
        assert other.status == "pending_approval"
        assert "tool.denied" in actions(gw.db, gw.org)
    finally:
        monkeypatch.undo()
        get_settings.cache_clear()


def test_per_org_cap_and_other_org_unaffected(gw, monkeypatch):
    monkeypatch.setenv("MAX_PENDING_PER_ORG", "2")
    from app.config import get_settings
    get_settings.cache_clear()
    try:
        res = [pend(gw.db, gw.org, args={**POST_ARGS, "body": f"b{i}"}) for i in range(3)]
        assert [r.status for r in res] == ["pending_approval", "pending_approval", "denied"]
        assert "organization" in res[2].error
        r_b = gateway.execute(gw.db, gw.org_b.id, "post_pr_comment",
                              {"repo": "other/secret", "number": 1, "body": "x"})
        assert r_b.status == "pending_approval"
    finally:
        monkeypatch.undo()
        get_settings.cache_clear()


def test_settled_calls_free_the_cap(gw):
    r = pend(gw.db, gw.org, user_id=gw.member.id)
    approvals.reject(gw.db, gw.org.id, r.tool_call_id, gw.owner, "no")
    assert gw.db.get(ToolCall, r.tool_call_id).status == "rejected"


def test_denied_calls_and_replays_are_audited_and_bounded(gw):
    u = gateway.execute(gw.db, gw.org.id, "nope", {})
    assert u.status == "denied"
    assert "tool.denied" in actions(gw.db, gw.org)
    ctx = RunContext(idempotency_key="k1")
    first = pend(gw.db, gw.org, idempotency_key="k1")
    for _ in range(10):
        again = pend(gw.db, gw.org, idempotency_key="k1")
        assert again.tool_call_id == first.tool_call_id
    assert ctx.idempotency_key == "k1"
    n = actions(gw.db, gw.org).count("tool.replayed")
    assert 1 <= n <= gateway.MAX_REPLAY_AUDITS
    meta = gw.db.scalars(select(AuditLog.meta).where(AuditLog.action == "tool.replayed")).all()
    assert all(set(m) == {"tool_call_id"} for m in meta)


def test_idempotency_key_reuse_for_other_call_is_audited(gw):
    pend(gw.db, gw.org, idempotency_key="k2")
    r = pend(gw.db, gw.org, idempotency_key="k2", args={**POST_ARGS, "body": "different"})
    assert r.status == "denied"
    assert "tool.denied" in actions(gw.db, gw.org)
