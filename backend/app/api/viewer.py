"""Code viewer endpoints: stored file content and lazily fetched blame."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from app.api.deps import OrgContext, org_context
from app.db import get_db
from app.schemas import BlameOut, FileOut
from app.services import viewer as svc

router = APIRouter(tags=["viewer"])

PathQ = Annotated[
    str, Query(min_length=1, max_length=500, description="Repository-relative file path")
]
ShaQ = Annotated[
    str,
    Query(
        min_length=7,
        max_length=64,
        pattern=r"^[0-9a-fA-F]+$",
        description="Commit sha from a citation (7 to 40 hex chars)",
    ),
]


@router.get(
    "/orgs/{org_id}/repos/{repo_id}/file",
    response_model=FileOut,
    summary="Stored content of an indexed file",
)
def get_file(
    repo_id: uuid.UUID,
    path: PathQ,
    sha: ShaQ,
    ctx: OrgContext = Depends(org_context),
    db: Session = Depends(get_db),
) -> FileOut:
    """Owner or member. Content comes from the index (no GitHub call). `stale` is true when the
    requested sha differs from the commit the file was last indexed at."""
    try:
        return FileOut(**svc.get_file(db, ctx.org_id, repo_id, path, sha))
    except svc.ViewerError as e:
        raise HTTPException(e.status_code, e.detail) from None


@router.get(
    "/orgs/{org_id}/repos/{repo_id}/blame",
    response_model=BlameOut,
    summary="Line blame for a file at a commit (lazy, cached)",
)
def get_blame(
    repo_id: uuid.UUID,
    path: PathQ,
    sha: ShaQ,
    ctx: OrgContext = Depends(org_context),
    db: Session = Depends(get_db),
) -> BlameOut:
    """Owner or member. Fetched from GitHub (read-only GraphQL) on first request and cached
    permanently per (repo, sha, path). Returns 502 if GitHub fails (nothing is cached)."""
    try:
        return BlameOut(**svc.get_blame(db, ctx.org_id, repo_id, path, sha))
    except svc.ViewerError as e:
        raise HTTPException(e.status_code, e.detail) from None
