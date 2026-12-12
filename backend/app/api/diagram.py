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
