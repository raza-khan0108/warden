"""Repository connection, ingestion triggers, jobs and chunk browsing (all org-scoped)."""
import uuid
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from app.api.deps import OrgContext, org_context, require_owner
from app.db import get_db
from app.schemas import (
    ChunkOut,
    GithubRepoOut,
    IngestOut,
    IngestRequest,
    JobOut,
    RepoConnect,
    RepoConnectOut,
    RepoFromUrl,
    RepoOut,
    RepoUpdate,
)
from app.services import public_repos
from app.services import repos as svc

router = APIRouter(tags=["repos"])


def _guard(fn, *args, **kwargs):
    try:
        return fn(*args, **kwargs)
    except svc.RepoError as e:
        raise HTTPException(e.status_code, e.detail) from None


@router.get(
    "/orgs/{org_id}/github/repos",
    response_model=list[GithubRepoOut],
    summary="List repositories available to the org's GitHub installation",
)
def github_repos(ctx: OrgContext = Depends(org_context), db: Session = Depends(get_db)):
    """Owner or member. 409 if the org has no GitHub installation; 502 if GitHub fails."""
    return _guard(svc.list_github_repos, db, ctx.org_id)


@router.post(
    "/orgs/{org_id}/repos",
    response_model=RepoConnectOut,
    status_code=201,
    summary="Connect a repository and start a full index",
)
def connect_repo(
    body: RepoConnect, ctx: OrgContext = Depends(require_owner), db: Session = Depends(get_db)
):
    """Owner only. The repo must be in the installation's repo list (422 otherwise); name
    and default branch are taken from GitHub. 409 if already connected. Enqueues a `full`
    ingestion job (asynchronous: poll `GET /orgs/{org_id}/repos`)."""
    repo, job = _guard(svc.connect_repo, db, ctx.org_id, body.github_repo_id)
    return {"repo": svc.repo_view(db, ctx.org_id, repo.id), "job": job}


@router.post(
    "/orgs/{org_id}/repos/from-url",
    response_model=RepoConnectOut,
    status_code=201,
    summary="Add a public GitHub repository by link and start a full index",
)
def connect_repo_from_url(
    body: RepoFromUrl, ctx: OrgContext = Depends(require_owner), db: Session = Depends(get_db)
):
    """Owner only. `url` is `https://github.com/owner/name` (also `owner/name`, `.git`,
    `/tree/...`, `www.`); any other host, userinfo, port or scheme is 422. The repository must be
    public: private and non-existent repositories both return the same 422 message so private
    repository names are not revealed. The repo is stored read-only (`source=public_url`): no PR
    reviews or write actions, no webhooks (re-index manually). 409 if already connected; 429 over
    the per-user repository cap or the per-user rate limit. Enqueues a `full` ingestion job."""
    repo, job = _guard(public_repos.add_public_repo, db, ctx.org_id, ctx.user.id, body.url)
    return {"repo": svc.repo_view(db, ctx.org_id, repo.id), "job": job}


@router.get(
    "/orgs/{org_id}/repos",
    response_model=list[RepoOut],
    summary="List connected repositories with index status",
)
def list_repos(ctx: OrgContext = Depends(org_context), db: Session = Depends(get_db)):
    """Owner or member. Includes index status, last indexed sha, latest job summary and
    document/chunk counts."""
    return svc.list_repos(db, ctx.org_id)


@router.patch(
    "/orgs/{org_id}/repos/{repo_id}",
    response_model=RepoOut,
    summary="Update a repository's privacy flag and/or auto-review setting",
)
def update_repo(
    repo_id: uuid.UUID,
    body: RepoUpdate,
    ctx: OrgContext = Depends(require_owner),
    db: Session = Depends(get_db),
):
    """Owner only. `is_private=true` is always allowed. `is_private=false` is rejected with
    409 if GitHub reports the repository private. `auto_review_prs` toggles automatic PR review
    drafts (default off). At least one field is required (422 otherwise). 404 if the repo is
    not in this org."""
    if body.is_private is not None:
        _guard(svc.set_privacy, db, ctx.org_id, repo_id, body.is_private)
    if body.auto_review_prs is not None:
        _guard(svc.set_auto_review, db, ctx.org_id, repo_id, body.auto_review_prs)
    return svc.repo_view(db, ctx.org_id, repo_id)


@router.post(
    "/orgs/{org_id}/repos/{repo_id}/ingest",
    response_model=IngestOut,
    status_code=202,
    summary="Trigger (re)indexing of a repository",
)
def ingest(
    repo_id: uuid.UUID,
    body: IngestRequest | None = None,
    ctx: OrgContext = Depends(require_owner),
    db: Session = Depends(get_db),
):
    """Owner only. `kind` is `full` (default) or `issues`. 409 if a job is already queued
    or running for this repository; 404 if the repo is not in this org."""
    kind = (body or IngestRequest()).kind
    return {"job": _guard(svc.trigger_ingest, db, ctx.org_id, repo_id, kind)}


@router.get(
    "/orgs/{org_id}/jobs",
    response_model=list[JobOut],
    summary="Recent ingestion jobs, newest first",
)
def jobs(
    repo_id: Annotated[
        uuid.UUID | None, Query(description="Only jobs of this repository")
    ] = None,
    status: Annotated[Literal["queued", "running", "completed", "failed"] | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    ctx: OrgContext = Depends(org_context),
    db: Session = Depends(get_db),
):
    """Owner or member. Org-scoped; unknown or foreign `repo_id` yields an empty list."""
    return svc.list_jobs(db, ctx.org_id, repo_id, status, limit)


@router.get(
    "/orgs/{org_id}/repos/{repo_id}/chunks",
    response_model=list[ChunkOut],
    summary="Browse stored chunks (line ranges, symbols, preview)",
)
def chunks(
    repo_id: uuid.UUID,
    path: Annotated[
        str | None, Query(max_length=500, description="File path or directory prefix")
    ] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    ctx: OrgContext = Depends(org_context),
    db: Session = Depends(get_db),
):
    """Read-only, ordered by path then start line. Owner or member."""
    return _guard(svc.list_chunks, db, ctx.org_id, repo_id, path, limit)



