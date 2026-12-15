"""Policy engine: risk comes from code; DB rows can only tighten."""
import pytest
from sqlalchemy.exc import IntegrityError

from app.mcp import gateway, github_tools, registry
from app.models import ToolPolicy
from app.services import policy
from tests.gw_support import pend

READ_ARGS = {"repo": "acme/app", "number": 1}


def test_registry_risk_classification():
    risks = {t.name: t.risk for t in registry.all_tools()}
    assert {n for n, r in risks.items() if r == "write"} == {"post_pr_comment", "create_issue"}
    assert {n for n, r in risks.items() if r == "read"} == {
        "search_chunks", "get_file_at_sha", "list_issues", "get_issue", "list_pulls",
        "get_pull", "get_pr_diff"}
    for t in registry.all_tools():
        assert t.schema["additionalProperties"] is False


def test_default_policy(gw):
    for t in registry.all_tools():
        p = policy.resolve(gw.db, gw.org.id, t)
        assert p.enabled and p.risk == t.risk and p.requires_approval == (t.risk == "write")


def test_db_check_rejects_loosened_write(gw):
    """Layer 1: Postgres CHECK ck_tool_policies_write_needs_approval."""
    gw.db.add(ToolPolicy(org_id=gw.org.id, tool="post_pr_comment", risk="write",
                         requires_approval=False))
    with pytest.raises(IntegrityError) as e:
        gw.db.commit()
    assert "ck_tool_policies_write_needs_approval" in str(e.value)
    gw.db.rollback()


def test_code_ignores_loose_row_that_passes_the_check(gw):
    """Layer 2: a row mislabelled risk='read' passes the CHECK, but the registry risk wins."""
    db = gw.db
    db.add(ToolPolicy(org_id=gw.org.id, tool="post_pr_comment", risk="read",
                      requires_approval=False))
    db.add(ToolPolicy(org_id=None, tool="create_issue", risk="read", requires_approval=False))
    db.commit()
    for name in ("post_pr_comment", "create_issue"):
        p = policy.resolve(db, gw.org.id, registry.get(name))
        assert p.risk == "write" and p.requires_approval is True
    r = pend(db, gw.org)
    assert r.status == "pending_approval"
    assert github_tools.FAKE_WRITER_CALLS == []


def test_read_can_be_tightened_to_require_approval(gw):
    gw.db.add(ToolPolicy(org_id=gw.org.id, tool="get_issue", risk="read", requires_approval=True))
    gw.db.commit()
    p = policy.resolve(gw.db, gw.org.id, registry.get("get_issue"))
    assert p.requires_approval and p.enabled and p.risk == "read"
    r = gateway.execute(gw.db, gw.org.id, "get_issue", READ_ARGS)
    assert r.status == "pending_approval" and r.result is None


def test_disabled_tool_is_denied_and_handler_not_run(gw, monkeypatch):
    gw.db.add(ToolPolicy(org_id=gw.org.id, tool="get_issue", risk="read",
                         requires_approval=False, enabled=False))
    gw.db.commit()
    boom = []
    monkeypatch.setitem(github_tools.READ_HANDLERS, "get_issue", lambda *a: boom.append(1))
    r = gateway.execute(gw.db, gw.org.id, "get_issue", READ_ARGS)
    assert r.status == "denied" and "disabled" in r.error and boom == []


def test_disabled_write_tool_is_denied(gw):
    gw.db.add(ToolPolicy(org_id=gw.org.id, tool="post_pr_comment", risk="write",
                         requires_approval=True, enabled=False))
    gw.db.commit()
    assert pend(gw.db, gw.org).status == "denied"


def test_global_row_applies_to_all_orgs(gw):
    gw.db.add(ToolPolicy(org_id=None, tool="get_pull", risk="read", requires_approval=False,
                         enabled=False))
    gw.db.commit()
    assert gateway.execute(gw.db, gw.org.id, "get_pull",
                           {"repo": "acme/app", "number": 2}).status == "denied"


def test_org_override_does_not_affect_other_orgs(gw):
    gw.db.add(ToolPolicy(org_id=gw.org.id, tool="get_issue", risk="read", requires_approval=True))
    gw.db.add(ToolPolicy(org_id=gw.org.id, tool="get_pull", risk="read",
                         requires_approval=False, enabled=False))
    gw.db.commit()
    assert policy.resolve(gw.db, gw.org_b.id, registry.get("get_issue")).requires_approval is False
    assert policy.resolve(gw.db, gw.org_b.id, registry.get("get_pull")).enabled is True
    r = gateway.execute(gw.db, gw.org_b.id, "get_issue", {"repo": "other/secret", "number": 1})
    assert r.status == "completed"


def test_unknown_tool_denied_with_row_and_no_handler(gw):
    for name in ("nope", "approve_all", "set_policy", "", "post_pr_comment ", "POST_PR_COMMENT"):
        r = gateway.execute(gw.db, gw.org.id, name, {"repo": "acme/app"})
        assert r.status == "denied" and r.error == "unknown tool", name
    assert github_tools.FAKE_WRITER_CALLS == []


def test_non_string_tool_name_denied(gw):
    assert gateway.execute(gw.db, gw.org.id, None, {}).status == "denied"  # type: ignore[arg-type]


def test_unique_org_tool_policy_row(gw):
    gw.db.add(ToolPolicy(org_id=gw.org.id, tool="get_issue", risk="read", requires_approval=True))
    gw.db.commit()
    gw.db.add(ToolPolicy(org_id=gw.org.id, tool="get_issue", risk="read", requires_approval=True))
    with pytest.raises(IntegrityError):
        gw.db.commit()
    gw.db.rollback()
    # two global rows for the same tool also collide (coalesce index)
    gw.db.add(ToolPolicy(org_id=None, tool="get_issue", risk="read", requires_approval=True))
    gw.db.commit()
    gw.db.add(ToolPolicy(org_id=None, tool="get_issue", risk="read", requires_approval=False))
    with pytest.raises(IntegrityError):
        gw.db.commit()
    gw.db.rollback()
