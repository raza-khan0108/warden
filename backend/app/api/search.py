"""Hybrid (vector + full text) search over an organization's indexed content."""
import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from app.api.deps import OrgContext, org_context
from app.db import get_db
from app.schemas import SearchHitOut, SearchOut
from app.services import search as svc

router = APIRouter(tags=["search"])


@router.get(
    "/orgs/{org_id}/search",
    response_model=SearchOut,
    summary="Hybrid search over indexed code, docs, issues and PRs",
)
def search(
    q: Annotated[str, Query(min_length=1, max_length=500, description="Search query")],
    repo_id: Annotated[uuid.UUID | None, Query(description="Restrict to one repository")] = None,
    path: Annotated[
        str | None, Query(max_length=300, description="Only documents whose path starts with this")
    ] = None,
    k: Annotated[int, Query(description="Number of hits (clamped to 1..25)")] = 8,
    ctx: OrgContext = Depends(org_context),
    db: Session = Depends(get_db),
) -> SearchOut:
    """Owner or member. Combines pgvector cosine similarity and Postgres full text with
    reciprocal rank fusion (k=60). Returns 409 if the stored embeddings were produced by a
    different model than the configured query embedder (re-index to fix)."""
    try:
        hits = svc.hybrid_search(
            db, ctx.org_id, q, k=max(1, min(k, 25)), repository_id=repo_id, path_prefix=path
        )
    except svc.SearchError as e:
        raise HTTPException(e.status_code, e.detail) from None
    return SearchOut(
        query=q,
        hits=[SearchHitOut.model_validate(h, from_attributes=True) for h in hits],
    )
