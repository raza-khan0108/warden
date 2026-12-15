"""GET /orgs/{org_id}/repos/{repo_id}/diagram: read-only Mermaid architecture diagram."""

import uuid

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agents.diagram import run_diagram
from app.api.deps import OrgContext, org_context
from app.db import get_db
from app.models import Repository
from app.schemas import GraphStatusOut, OverviewOut
from app.services import diagram_cache
from app.services.diagram_overview import OverviewError, generate_overview

router = APIRouter(tags=["diagram"])


class DiagramOut(BaseModel):
    mermaid: str
    nodes: int
    edges: int
    truncated: bool
    sha: str
    run_id: uuid.UUID
    message: str | None = None


@router.get("/orgs/{org_id}/repos/{repo_id}/diagram", response_model=DiagramOut)
def get_diagram(
    repo_id: uuid.UUID,
    ctx: OrgContext = Depends(org_context),
    db: Session = Depends(get_db),
) -> DiagramOut:
    repo = db.scalar(
        select(Repository).where(Repository.id == repo_id, Repository.org_id == ctx.org_id)
    )
    if repo is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Repository not found")
    if not repo.last_indexed_sha:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "Repository has not been indexed yet; run indexing before requesting a diagram.",
        )
    result, run = run_diagram(db, ctx.org_id, repo, trigger="api")
    return DiagramOut(
        mermaid=result.mermaid,
        nodes=result.nodes,
        edges=result.edges,
        truncated=result.truncated,
        sha=repo.last_indexed_sha,
        run_id=run.id,
        message=result.message,
    )


def _indexed_repo(db: Session, org_id: uuid.UUID, repo_id: uuid.UUID, what: str) -> Repository:
    repo = db.scalar(
        select(Repository).where(Repository.id == repo_id, Repository.org_id == org_id)
    )
    if repo is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Repository not found")
    if not repo.last_indexed_sha:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            f"Repository has not been indexed yet; run indexing before requesting {what}.",
        )
    return repo


@router.get("/orgs/{org_id}/repos/{repo_id}/graph", response_model=GraphStatusOut)
def get_graph(
    repo_id: uuid.UUID,
    limit: int | None = Query(
        default=None, ge=1,
        description="Max nodes to return (default DIAGRAM_MAX_NODES, clamped to the hard max). "
        "Use `can_show_more` / `max_limit` in the response to ask for more.",
    ),
    retry: bool = Query(default=False, description="Restart a failed build"),
    ctx: OrgContext = Depends(org_context),
    db: Session = Depends(get_db),
) -> GraphStatusOut:
    """Cached internal-import graph of the repository at its indexed commit.

    The graph is built by a background job. Poll this endpoint while `status` is `building`
    (it is created on first request). When `ready`, `graph` holds the nodes (the top `limit`
    by import degree; `graph.truncated`/`total_modules` say when more exist and
    `graph.can_show_more` whether a larger `limit` returns them). If the repo was re-indexed,
    the previous commit's graph is returned with `stale: true` until the new one is ready.
    Node `label` is the basename, or the shortest unambiguous path suffix on collisions.
    Deterministic; no LLM is involved.
    """
    repo = _indexed_repo(db, ctx.org_id, repo_id, "a graph")
    return GraphStatusOut(**diagram_cache.get_status(db, ctx.org_id, repo, limit, retry))


@router.post("/orgs/{org_id}/repos/{repo_id}/diagram/overview", response_model=OverviewOut)
def create_overview(
    repo_id: uuid.UUID,
    ctx: OrgContext = Depends(org_context),
    db: Session = Depends(get_db),
) -> OverviewOut:
    """Generate (or serve from cache) an AI architecture overview as validated Mermaid.

    Goes through the LLM router and its privacy gate: private repositories are only sent to
    local or paid no-training providers (409 with the fix otherwise). Counts toward the org's
    daily token budget (429 `token_budget_exceeded`). Invalid model output falls back to a
    deterministic folder-level diagram (`source: "fallback"`).
    """
    repo = _indexed_repo(db, ctx.org_id, repo_id, "an overview")
    try:
        res = generate_overview(db, ctx.org_id, repo)
    except OverviewError as e:
        raise HTTPException(e.status_code, e.detail) from e
    return OverviewOut(**res.__dict__)
