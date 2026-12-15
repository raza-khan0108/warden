"""Plain-text repository export for pasting into LLM prompts."""
import uuid
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import PlainTextResponse
from sqlalchemy.orm import Session

from app.api.deps import OrgContext, org_context
from app.db import get_db
from app.services import export as svc
from app.services import repos as repo_svc

router = APIRouter(tags=["repos"])


@router.get(
    "/orgs/{org_id}/repos/{repo_id}/export",
    response_class=PlainTextResponse,
    summary="Export indexed files as one text document",
)
def export_repo(
    repo_id: uuid.UUID,
    paths: Annotated[
        str | None,
        Query(max_length=2000, description="Comma-separated files or directory prefixes"),
    ] = None,
    format: Annotated[  # noqa: A002
        Literal["text"], Query(description="Only `text` is supported")
    ] = "text",
    ctx: OrgContext = Depends(org_context),
    db: Session = Depends(get_db),
) -> PlainTextResponse:
    """Owner or member. Header, directory tree, then each indexed code/doc file with numbered
    lines. Issues and PRs are excluded. Output is capped at 2 MB with a truncation notice."""
    try:
        repo = repo_svc.get_repo(db, ctx.org_id, repo_id)
    except repo_svc.RepoError as e:
        raise HTTPException(e.status_code, e.detail) from None
    return PlainTextResponse(svc.build_export(db, ctx.org_id, repo, paths))
