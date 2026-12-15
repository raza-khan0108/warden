"""Helpers shared by the MCP gateway tests."""
from sqlalchemy import select, text

from app.mcp import gateway
from app.models import AuditLog

POST_ARGS = {"repo": "acme/app", "number": 2, "body": "hi"}


def pend(db, org, tool="post_pr_comment", args=None, **ctx):
    """Create a pending write call through the gateway (never executes anything)."""
    return gateway.execute(
        db, org.id, tool, dict(POST_ARGS) if args is None else args, gateway.RunContext(**ctx)
    )


def actions(db, org):
    db.commit()
    return [r.action for r in db.scalars(
        select(AuditLog).where(AuditLog.org_id == org.id).order_by(AuditLog.ts, AuditLog.id))]


def dump_all(db) -> str:
    """Every row of every public table as text (for 'secret appears nowhere' assertions)."""
    db.commit()
    names = db.scalars(text("SELECT tablename FROM pg_tables WHERE schemaname='public'")).all()
    parts = []
    for n in names:
        parts += db.scalars(text(f'SELECT row_to_json(t)::text FROM "{n}" t')).all()
    return "\n".join(parts)


def script_llm(monkeypatch, *responses):
    """Make the gateway agent use a scripted FakeLLM. Returns the fake (inspect `.calls`)."""
    import json

    from app.agents import gateway_agent as ga
    from app.services.llm import FakeLLM
    from app.services.llm_limits import LimitManager
    from app.services.llm_router import LLMRouter

    fake = FakeLLM(responses=[r if isinstance(r, str) else json.dumps(r) for r in responses])
    monkeypatch.setattr(ga, "build_router", lambda: LLMRouter([fake], limits=LimitManager()))
    return fake


def run_agent(gw, user, message="do it", org=None):
    r = gw.c(user).post(f"/orgs/{(org or gw.org).id}/agent/runs", json={"message": message})
    assert r.status_code == 200, r.text
    return r.json()
