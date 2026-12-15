"""Gateway agent API. The agent can only propose writes (pending approvals); see
app/agents/gateway_agent.py. Members may view runs they created; owners any run in the org."""
import uuid

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agents import gateway_agent
from app.api.deps import OrgContext, org_context
from app.db import get_db
from app.models import AgentRun, Repository, Role, ToolCall
from app.schemas import AgentRunOut, AgentRunRequest, ToolCallOut

router = APIRouter(tags=["agent"])


def _out(db: Session, org_id: uuid.UUID, run: AgentRun) -> AgentRunOut:
    calls = db.scalars(
        select(ToolCall)
        .where(ToolCall.org_id == org_id, ToolCall.agent_run_id == run.id)
        .order_by(ToolCall.created_at, ToolCall.id)
    ).all()
    o = run.output or {}
    return AgentRunOut(
        id=run.id, status=run.status, final=o.get("final"), error=o.get("error"),
        steps=run.steps or 0, tokens=run.tokens,
        cost=float(run.cost) if run.cost is not None else None, trace_id=run.trace_id,
        tool_calls=[ToolCallOut.model_validate(c) for c in calls],
    )


@router.post("/orgs/{org_id}/agent/runs", response_model=AgentRunOut,
             summary="Run the gateway agent on a request (synchronous)")
def create_run(body: AgentRunRequest, ctx: OrgContext = Depends(org_context),
               db: Session = Depends(get_db)):
    """Owner or member. Reads run immediately; a write stops the run at `awaiting_approval`
    with a pending tool call an owner must approve. The agent never performs a write itself."""
    if body.repo_id is not None and db.scalar(
        select(Repository.id).where(Repository.id == body.repo_id, Repository.org_id == ctx.org_id)
    ) is None:
        raise HTTPException(404, "Repository not found")
    run = gateway_agent.run_agent(db, ctx.org_id, ctx.user.id, body.message, body.repo_id)
    return _out(db, ctx.org_id, run)


@router.get("/orgs/{org_id}/agent/runs/{run_id}", response_model=AgentRunOut,
            summary="Get an agent run with its tool calls")
def get_run(run_id: uuid.UUID, ctx: OrgContext = Depends(org_context),
            db: Session = Depends(get_db)):
    q = select(AgentRun).where(
        AgentRun.id == run_id, AgentRun.org_id == ctx.org_id,
        AgentRun.agent_name == gateway_agent.AGENT_NAME,
    )
    if ctx.membership.role != Role.owner:
        q = q.where(AgentRun.user_id == ctx.user.id)
    run = db.scalar(q)
    if run is None:
        raise HTTPException(404, "Agent run not found")
    return _out(db, ctx.org_id, run)
