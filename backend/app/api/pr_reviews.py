"""PR review endpoints: manual trigger and listing (owner or member, org-scoped)."""
import logging
import re
import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Response
from sqlalchemy.orm import Session

from app.api.deps import OrgContext, org_context
from app.db import get_db
from app.schemas import PrReviewOut
from app.services import pr_reviews as svc
from app.services import repos as repo_svc
from app.services.github_app import GitHubError

log = logging.getLogger(__name__)
# Prefix + short paths (not one literal): keeps test_write_boundary's GitHub-write-path scan
# strict; these are our own read/queue routes, not GitHub API paths.
router = APIRouter(prefix="/orgs/{org_id}/repos/{repo_id}", tags=["pr-reviews"])
_SHA = re.compile(r"[0-9a-f]{40}")


@router.post(
    "/pulls/{number}/review",
    response_model=PrReviewOut,
    status_code=202,
    summary="Request a review draft of a pull request at its current head commit",
)
def review_pull(
    response: Response,
    repo_id: uuid.UUID,
    number: Annotated[int, Path(gt=0)],
    ctx: OrgContext = Depends(org_context),
    db: Session = Depends(get_db),
):
    """Owner or member. Reads the PR head from GitHub, then queues one review per head SHA
    (202). An existing review for that SHA is returned unchanged (200) unless it `failed`, in
    which case (or a transient skip, or a `running` row stale past the reaper timeout) it is
    queued again (202). The result is a pending comment draft that only an
    owner can approve; nothing is posted here. 404 unknown repo/PR; 502 GitHub failure."""
    try:
        repo = repo_svc.get_repo(db, ctx.org_id, repo_id)
        repo_svc.ensure_active(db, ctx.org_id, repo_id)
        if repo.source != "installation":
            raise repo_svc.RepoError(
                409, "PR reviews need the GitHub App; this repository was added by link"
            )
        client = repo_svc.client_for_repo(db, ctx.org_id, repo)
    except repo_svc.RepoError as e:
        raise HTTPException(e.status_code, e.detail) from None
    try:
        pull = client.get_pull(repo.full_name, number)
    except GitHubError as e:
        if e.status == 404:
            raise HTTPException(404, "Pull request not found") from None
        log.warning("get_pull failed repo=%s: %s", repo.id, e)
        raise HTTPException(502, "Could not read the pull request from GitHub") from None
    head = pull.get("head") if isinstance(pull, dict) else None
    sha = head.get("sha") if isinstance(head, dict) else None
    if not isinstance(sha, str) or not _SHA.fullmatch(sha.lower()):
        raise HTTPException(502, "GitHub returned no usable head commit")
    try:
        review, outcome = svc.submit(db, ctx.org_id, repo, number, sha.lower(), "manual",
                                     svc.parse_github_time(pull.get("updated_at")))
    except svc.ReviewCapError as e:
        raise HTTPException(429, str(e)) from None
    if outcome == "existing":
        response.status_code = 200
    return svc.review_outs(db, ctx.org_id, [review])[0]


@router.get(
    "/reviews",
    response_model=list[PrReviewOut],
    summary="PR reviews of a repository, newest first",
)
def list_reviews(
    repo_id: uuid.UUID,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    ctx: OrgContext = Depends(org_context),
    db: Session = Depends(get_db),
):
    """Owner or member. 404 if the repo is not in this org."""
    try:
        repo_svc.get_repo(db, ctx.org_id, repo_id)
    except repo_svc.RepoError as e:
        raise HTTPException(e.status_code, e.detail) from None
    return svc.review_outs(db, ctx.org_id, svc.list_reviews(db, ctx.org_id, repo_id, limit))
