"""Audit log: DB-level append-only, org survival, API filters, authz."""
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError

from app.db import engine
from app.main import app
from app.models import AuditLog
from app.services import audit
from tests.gw_support import actions, pend


def _raw_fail(sql, params=None):
    """Run SQL on a raw DBAPI connection (no ORM, no session) and expect a DB error."""
    conn = engine.raw_connection()
    try:
        cur = conn.cursor()
        with pytest.raises(Exception) as e:
            cur.execute(sql, params or ())
        msg = str(e.value)
        conn.rollback()
        return msg
    finally:
        conn.close()


def _raw_scalar(sql, params=None):
    conn = engine.raw_connection()
    try:
        cur = conn.cursor()
        cur.execute(sql, params or ())
        return cur.fetchone()[0]
    finally:
        conn.rollback()
        conn.close()


@pytest.fixture
def seeded(gw):
    pend(gw.db, gw.org)
    gw.db.commit()
    return gw


# ----------------------------------------------------------- 6. append-only at the DB level

@pytest.mark.parametrize("sql", [
    "UPDATE audit_logs SET actor = 'evil'",
    "UPDATE audit_logs SET metadata = '{}'::jsonb",
    "UPDATE audit_logs SET org_id = gen_random_uuid()",
    "DELETE FROM audit_logs",
    "DELETE FROM audit_logs WHERE true",
    "TRUNCATE audit_logs",
    "TRUNCATE audit_logs CASCADE",
])
def test_update_delete_truncate_fail_with_raw_connection(seeded, sql):
    before = _raw_scalar("SELECT count(*) FROM audit_logs")
    assert before > 0
    msg = _raw_fail(sql)
    assert "append-only" in msg
    assert _raw_scalar("SELECT count(*) FROM audit_logs") == before


def test_failed_tamper_leaves_rows_unchanged(seeded):
    snap = _raw_scalar("SELECT md5(string_agg(t::text, '|' ORDER BY id)) FROM audit_logs t")
    _raw_fail("UPDATE audit_logs SET action = 'x'")
    _raw_fail("DELETE FROM audit_logs")
    assert _raw_scalar(
        "SELECT md5(string_agg(t::text, '|' ORDER BY id)) FROM audit_logs t") == snap


def test_insert_is_still_allowed(seeded):
    conn = engine.raw_connection()
    try:
        cur = conn.cursor()
        cur.execute("INSERT INTO audit_logs (id, org_id, actor, action) "
                    "VALUES (gen_random_uuid(), gen_random_uuid(), 'a', 'x.y')")
        conn.rollback()
    finally:
        conn.close()


def test_no_fk_from_audit_logs_to_organizations():
    assert _raw_scalar(
        "SELECT count(*) FROM pg_constraint WHERE conrelid = 'audit_logs'::regclass "
        "AND contype = 'f'") == 0


def test_deleting_org_does_not_remove_its_audit_rows(gw):
    pend(gw.db, gw.org)
    gw.db.commit()
    org_id = gw.org.id
    n = len(actions(gw.db, gw.org))
    assert n >= 2
    other_n = len(actions(gw.db, gw.org_b))
    # raw delete of the org (cascades tool_calls/approvals/etc, but not audit_logs)
    conn = engine.raw_connection()
    try:
        cur = conn.cursor()
        cur.execute("DELETE FROM organizations WHERE id = %s", (str(org_id),))
        conn.commit()
    finally:
        conn.close()
    gw.db.expire_all()
    left = gw.db.scalars(select(AuditLog).where(AuditLog.org_id == org_id)).all()
    assert len(left) == n
    assert len(actions(gw.db, gw.org_b)) == other_n
    assert _raw_scalar("SELECT count(*) FROM tool_calls WHERE org_id = %s", (str(org_id),)) == 0


def test_service_has_no_update_or_delete_helper():
    public = {n for n in dir(audit) if not n.startswith("_")}
    assert not {n for n in public if n.lower().startswith(("update", "delete", "remove", "purge"))}


def test_record_orders_within_one_transaction(gw):
    for i in range(5):
        audit.record(gw.db, gw.org.id, "t", f"a.{i}")
    gw.db.commit()
    got = [a for a in actions(gw.db, gw.org) if a.startswith("a.")]
    assert got == [f"a.{i}" for i in range(5)]


# --------------------------------------------------------------------------- 13. API

def _audit(gw, user=None, org=None, **q):
    org = org or gw.org
    qs = "&".join(f"{k}={v}" for k, v in q.items())
    return gw.c(user or gw.owner).get(f"/orgs/{org.id}/audit" + (f"?{qs}" if qs else ""))


def test_api_requires_owner_and_auth(seeded, client):
    assert _audit(seeded, seeded.member).status_code == 403
    assert client.get(f"/orgs/{seeded.org.id}/audit").status_code == 401
    assert _audit(seeded, seeded.owner_b).status_code == 403  # not a member of org A
    assert _audit(seeded).status_code == 200


def test_api_is_org_scoped(gw):
    pend(gw.db, gw.org)
    pend(gw.db, gw.org_b, args={"repo": "other/secret", "number": 1, "body": "b"})
    a = _audit(gw).json()
    b = _audit(gw, gw.owner_b, gw.org_b).json()
    assert a and b
    assert {r["org_id"] for r in a} == {str(gw.org.id)}
    assert {r["org_id"] for r in b} == {str(gw.org_b.id)}
    assert {r["id"] for r in a}.isdisjoint({r["id"] for r in b})


def test_filters_action_actor_target_since(gw):
    pend(gw.db, gw.org, run_id=None, actor="agent")
    pend(gw.db, gw.org, args={"repo": "acme/app", "number": 3, "body": "z"}, actor="bot")
    gw.db.commit()
    rows = _audit(gw, action="tool.pending_approval").json()
    assert len(rows) == 2 and {r["action"] for r in rows} == {"tool.pending_approval"}
    assert {r["actor"] for r in _audit(gw, actor="bot").json()} == {"bot"}
    assert _audit(gw, actor="nobody").json() == []
    t = _audit(gw, target="post_pr_comment").json()
    assert t and {r["target"] for r in t} == {"post_pr_comment"}
    assert _audit(gw, target="create_issue").json() == []
    future = (datetime.now(timezone.utc) + timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%S")
    assert _audit(gw, since=future).json() == []
    past_ = (datetime.now(timezone.utc) - timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%S")
    assert len(_audit(gw, since=past_).json()) == len(_audit(gw).json())
    assert _audit(gw, since="garbage").status_code == 422


def test_filters_combine_with_and(gw):
    pend(gw.db, gw.org, actor="bot")
    assert _audit(gw, actor="bot", action="tool.denied").json() == []
    assert len(_audit(gw, actor="bot", action="tool.requested").json()) == 1


def test_limit_cap_and_ordering(gw):
    for i in range(60):
        audit.record(gw.db, gw.org.id, "t", "bulk.x", f"n{i}")
    gw.db.commit()
    assert len(_audit(gw, action="bulk.x", limit=5).json()) == 5
    assert len(_audit(gw, action="bulk.x", limit=200).json()) == 60
    assert _audit(gw, limit=201).status_code == 422
    assert _audit(gw, limit=0).status_code == 422
    assert _audit(gw, limit=-1).status_code == 422
    assert len(_audit(gw).json()) == 50  # default
    ts = [r["ts"] for r in _audit(gw, action="bulk.x").json()]
    assert ts == sorted(ts, reverse=True)  # newest first


def test_output_shape_uses_metadata_key(seeded):
    r = _audit(seeded, action="tool.pending_approval").json()[0]
    assert set(r) == {"id", "org_id", "actor", "action", "target", "metadata", "ts"}
    assert r["metadata"]["repo"] == "acme/app"


def test_no_mutating_routes_on_audit(gw):
    paths = {p: v for p, v in app.openapi()["paths"].items() if "/audit" in p}
    assert paths
    for p, ops in paths.items():
        assert set(ops) <= {"get", "head", "options"}, (p, set(ops))
    c = gw.c(gw.owner)
    url = f"/orgs/{gw.org.id}/audit"
    for m in ("post", "put", "patch", "delete"):
        assert getattr(c, m)(url).status_code == 405
        assert getattr(c, m)(f"{url}/{uuid.uuid4()}").status_code in (404, 405)


def test_audit_never_changed_by_approvals_flow(gw):
    tc = pend(gw.db, gw.org).tool_call_id
    before = _audit(gw).json()
    gw.c(gw.owner).post(f"/orgs/{gw.org.id}/approvals/{tc}/approve")
    after = _audit(gw, limit=200).json()
    ids_after = {r["id"] for r in after}
    assert {r["id"] for r in before} <= ids_after  # append only: old rows all still present
    assert len(after) > len(before)


def test_raw_text_sql_cannot_be_used_via_orm_update(seeded):
    """Even the ORM path (UPDATE through a session) is blocked by the trigger."""
    with pytest.raises(DBAPIError):
        seeded.db.execute(text("UPDATE audit_logs SET actor='x'"))
        seeded.db.commit()
    seeded.db.rollback()
