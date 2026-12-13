"""GET /orgs/{org_id}/repos/{repo_id}/diagram: read-only Mermaid architecture diagram."""

import uuid

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agents.diagram import run_diagram
from app.api.deps import OrgContext, org_context
from app.db import get_db
from app.models import Repository
from app.schemas import GraphOut, OverviewOut
from app.services.diagram_graph import build_graph, load_raw_graph
from app.services.diagram_overview import OverviewError, generate_overview
from app.services.symbol_graph import ensure_graph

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


@router.get("/orgs/{org_id}/repos/{repo_id}/graph", response_model=GraphOut)
def get_graph(
    repo_id: uuid.UUID,
    ctx: OrgContext = Depends(org_context),
    db: Session = Depends(get_db),
) -> GraphOut:
    """Structured internal-import graph of the repository at its indexed commit.

    Nodes are source files (capped at 250 by import degree, `truncated` says when more exist),
    edges are internal imports only. Deterministic; no LLM is involved.
    """
    repo = _indexed_repo(db, ctx.org_id, repo_id, "a graph")
    sha = ensure_graph(db, ctx.org_id, repo)
    return GraphOut(**build_graph(load_raw_graph(db, ctx.org_id, repo.id, sha), sha))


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
