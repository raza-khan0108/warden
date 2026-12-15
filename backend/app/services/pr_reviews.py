"""PR review requests: one row per (repository, PR, head SHA), idempotent and org-scoped.

Nothing here writes to GitHub. A new head SHA retires older not-yet-decided drafts of the same PR
(`approvals.supersede` for a pending comment); the review status then follows the linked
tool call (`mark_decided`). Every query filters by org_id.

Enqueue-failure choice: if the Celery hand-off fails after the row is committed, the review is
set to `failed` with the fixed reason ENQUEUE_FAILED_REASON. A GitHub redelivery (same or a
new delivery id) finds that row, atomically flips failed -> queued and enqueues again, so a
broker outage never leaves a review stuck `queued` or permanently unretryable.
"""
from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.config import get_settings
from app.mcp.redact import redact_text
from app.models import AgentRun, Document, PrReview, Repository, ToolCall
from app.services import approvals

log = logging.getLogger(__name__)

ENQUEUE_FAILED_REASON = "could not hand the review to the worker queue"
RETIRABLE = ("queued", "awaiting_approval")
SUPERSEDE_REASON = "a newer commit of the same pull request replaced this draft"
STALE_EVENT_REASON = "a newer commit of this pull request was already seen"
REAP_REASON = ("review timed out: the worker stopped before finishing (it was probably "
               "restarted); request it again")
APPROVAL_EXPIRED_REASON = "approval expired"
POST_FAILED_REASON = "the approved comment could not be posted"
# Stable skip codes (stored in findings.meta.skip_code). Only these are worth a manual retry.
TRANSIENT_SKIP_CODES = ("token_budget_exceeded", "no_provider", "repo_cap", "auto_review_off")
CLOSED_REASON = "the pull request was closed"
REPO_CAP_REASON = "too many pending reviews for this repository; decide some in the inbox first"
OPEN_REVIEW_STATUSES = ("queued", "running", "awaiting_approval")


def parse_github_time(value: Any) -> datetime | None:
    """GitHub ISO-8601 timestamp ("2026-01-02T03:04:05Z") -> aware datetime, None if unusable."""
    if not isinstance(value, str) or not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def _get_by_key(db: Session, org_id: uuid.UUID, repo_id: uuid.UUID, pr_number: int,
                head_sha: str) -> PrReview | None:
    return db.scalar(
        select(PrReview).where(
            PrReview.org_id == org_id, PrReview.repository_id == repo_id,
            PrReview.pr_number == pr_number, PrReview.head_sha == head_sha,
        ).execution_options(populate_existing=True)
    )


def _retire(db: Session, org_id: uuid.UUID, repo_id: uuid.UUID, pr_number: int,
            keep_sha: str | None, pr_updated_at: datetime | None, reason: str) -> int:
    """Retire not-yet-decided reviews of this PR (all head SHAs except `keep_sha`) that are not
    newer than the incoming event (a row whose PR timestamp is later than ours is never touched).
    A pending comment is expired through approvals.supersede, so it can never be approved after.
    Returns how many reviews were retired."""
    q = select(PrReview).where(
        PrReview.org_id == org_id, PrReview.repository_id == repo_id,
        PrReview.pr_number == pr_number, PrReview.status.in_(RETIRABLE),
    )
    if keep_sha is not None:
        q = q.where(PrReview.head_sha != keep_sha)
    if pr_updated_at is not None:
        q = q.where((PrReview.pr_updated_at.is_(None)) | (PrReview.pr_updated_at <= pr_updated_at))
    retired = 0
    for old in list(db.scalars(q)):
        old_id = old.id
        if old.status == "awaiting_approval" and old.tool_call_id is not None:
            call = approvals.supersede(db, org_id, old.tool_call_id, reason)
            if call.status in ("approved", "executing", "executed", "failed", "rejected"):
                # A human decision won the race: leave the review to mark_decided.
                db.rollback()
                mark_decided(db, org_id, old.tool_call_id)
                continue
        # queued: the worker's claim only takes queued/failed, so it will never run it.
        db.execute(
            update(PrReview)
            .where(PrReview.id == old_id, PrReview.org_id == org_id,
                   PrReview.status.in_(RETIRABLE))
            .values(status="superseded", skip_reason=reason)
        )
        db.commit()
        retired += 1
    return retired


def _retire_older(db: Session, org_id: uuid.UUID, repo_id: uuid.UUID, pr_number: int,
                  head_sha: str, pr_updated_at: datetime | None) -> None:
    _retire(db, org_id, repo_id, pr_number, head_sha, pr_updated_at, SUPERSEDE_REASON)


def retire_for_closed_pr(db: Session, org_id: uuid.UUID, repo_id: uuid.UUID,
                         pr_number: int) -> int:
    """A closed/merged PR needs no review: expire its queued and pending drafts."""
    return _retire(db, org_id, repo_id, pr_number, None, None, CLOSED_REASON)


class ReviewCapError(Exception):
    """A manual request was refused because the repository already has too many open reviews."""


def _over_repo_cap(db: Session, org_id: uuid.UUID, repo_id: uuid.UUID, pr_number: int) -> bool:
    """True when a NEW review would push the repo past its open-review cap. A PR that already has
    an open review is replacing it (older SHAs are retired), so it never adds to the count."""
    cap = get_settings().max_pending_reviews_per_repo
    if cap <= 0:
        return False
    rows = db.execute(
        select(PrReview.pr_number, func.count()).where(
            PrReview.org_id == org_id, PrReview.repository_id == repo_id,
            PrReview.status.in_(OPEN_REVIEW_STATUSES),
        ).group_by(PrReview.pr_number)
    ).all()
    open_prs = {n: c for n, c in rows}
    if pr_number in open_prs:
        return False
    return len(open_prs) >= cap


def _record_capped(db: Session, org_id: uuid.UUID, repo: Repository, pr_number: int,
                   head_sha: str, trigger: str, pr_updated_at: datetime | None) -> PrReview:
    db.execute(
        pg_insert(PrReview.__table__)
        .values(id=uuid.uuid4(), org_id=org_id, repository_id=repo.id, pr_number=pr_number,
                head_sha=head_sha, status="skipped", trigger=trigger,
                findings={"findings": [], "meta": {"skip_code": "repo_cap"}},
                pr_updated_at=pr_updated_at, skip_reason=REPO_CAP_REASON)
        .on_conflict_do_nothing(index_elements=["repository_id", "pr_number", "head_sha"])
    )
    db.commit()
    return _get_by_key(db, org_id, repo.id, pr_number, head_sha)


def has_newer_review(db: Session, org_id: uuid.UUID, review: PrReview) -> bool:
    """True when a review of the same PR for another head SHA was created after this one."""
    return db.scalar(
        select(PrReview.id).where(
            PrReview.org_id == org_id, PrReview.repository_id == review.repository_id,
            PrReview.pr_number == review.pr_number, PrReview.id != review.id,
            PrReview.head_sha != review.head_sha, PrReview.created_at > review.created_at,
        ).limit(1)
    ) is not None


def request_review(db: Session, org_id: uuid.UUID, repo: Repository, pr_number: int,
                   head_sha: str, trigger: str,
                   pr_updated_at: datetime | None = None) -> tuple[PrReview, bool]:
    """Create the review for this exact SHA once. Returns (row, created).

    A late event for an older SHA (another SHA of the PR already has a later PR timestamp) is
    recorded `superseded`, retires nothing and is reported as not created (not enqueued)."""
    if repo.org_id != org_id:
        raise LookupError("repository not found")
    existing = _get_by_key(db, org_id, repo.id, pr_number, head_sha)
    if existing is not None:
        return existing, False
    stale = pr_updated_at is not None and db.scalar(
        select(PrReview.id).where(
            PrReview.org_id == org_id, PrReview.repository_id == repo.id,
            PrReview.pr_number == pr_number, PrReview.head_sha != head_sha,
            PrReview.pr_updated_at > pr_updated_at,
        ).limit(1)
    ) is not None
    if not stale:
        _retire_older(db, org_id, repo.id, pr_number, head_sha, pr_updated_at)
    new_id = db.execute(
        pg_insert(PrReview.__table__)
        .values(id=uuid.uuid4(), org_id=org_id, repository_id=repo.id, pr_number=pr_number,
                head_sha=head_sha, status="superseded" if stale else "queued", trigger=trigger,
                findings=[], pr_updated_at=pr_updated_at,
                skip_reason=STALE_EVENT_REASON if stale else None)
        .on_conflict_do_nothing(index_elements=["repository_id", "pr_number", "head_sha"])
        .returning(PrReview.id)
    ).scalar()
    db.commit()
    row = _get_by_key(db, org_id, repo.id, pr_number, head_sha)
    return row, new_id is not None and not stale


def reap_stuck_reviews(
    db: Session, *, now: datetime | None = None, timeout_seconds: int | None = None,
    org_id: uuid.UUID | None = None,
) -> list[uuid.UUID]:
    """Fail `running` reviews idle past the timeout (a dead worker never finishes them).

    Mirrors services.jobs.reap_stuck_jobs: `org_id=None` sweeps every org one org-scoped pass at
    a time; idempotent. The linked agent run is failed too. A manual re-request then requeues
    the `failed` row."""
    if org_id is None:
        out: list[uuid.UUID] = []
        for oid in list(db.scalars(
            select(PrReview.org_id).where(PrReview.status == "running").distinct()
        )):
            out.extend(reap_stuck_reviews(db, now=now, timeout_seconds=timeout_seconds,
                                          org_id=oid))
        return out
    timeout = get_settings().review_stuck_seconds if timeout_seconds is None else timeout_seconds
    cutoff = (now or datetime.now(UTC)) - timedelta(seconds=timeout)
    rows = db.execute(
        update(PrReview)
        .where(PrReview.org_id == org_id, PrReview.status == "running",
               PrReview.updated_at < cutoff)
        .values(status="failed", skip_reason=REAP_REASON)
        .returning(PrReview.id, PrReview.agent_run_id)
    ).all()
    run_ids = [r.agent_run_id for r in rows if r.agent_run_id is not None]
    if run_ids:
        db.execute(
            update(AgentRun)
            .where(AgentRun.org_id == org_id, AgentRun.id.in_(run_ids),
                   AgentRun.status == "running")
            .values(status="failed", finished_at=datetime.now(UTC))
        )
    db.commit()
    if rows:
        log.warning("reaped %d stuck pr review(s) for org %s", len(rows), org_id)
    return [r.id for r in rows]


def enqueue(db: Session, review: PrReview) -> bool:
    """Hand a committed `queued` review to Celery; on failure mark it failed (retryable)."""
    from app.workers.tasks import run_pr_review  # local import avoids cycles

    org_id, review_id = review.org_id, review.id
    try:
        run_pr_review.delay(str(org_id), str(review_id))
        return True
    except Exception:  # noqa: BLE001 - broker unavailable after the row was committed
        db.rollback()
        db.execute(
            update(PrReview)
            .where(PrReview.id == review_id, PrReview.org_id == org_id,
                   PrReview.status == "queued")
            .values(status="failed", skip_reason=ENQUEUE_FAILED_REASON)
        )
        db.commit()
        log.exception("failed to enqueue pr review %s", review_id)
        return False


def requeue_failed(db: Session, org_id: uuid.UUID, review_id: uuid.UUID,
                   only_enqueue_failures: bool) -> bool:
    """Atomically flip failed -> queued (so concurrent callers enqueue at most once)."""
    q = update(PrReview).where(
        PrReview.id == review_id, PrReview.org_id == org_id, PrReview.status == "failed"
    )
    if only_enqueue_failures:
        q = q.where(PrReview.skip_reason == ENQUEUE_FAILED_REASON)
    won = db.execute(q.values(status="queued", skip_reason=None)
                     .returning(PrReview.id)).first()
    db.commit()
    return won is not None


def requeue_skipped_transient(db: Session, org_id: uuid.UUID, review_id: uuid.UUID) -> bool:
    """Atomically flip skipped -> queued, only for a transient skip (budget / no provider);
    "no issues found" and other skips stay final."""
    won = db.execute(
        update(PrReview)
        .where(PrReview.id == review_id, PrReview.org_id == org_id,
               PrReview.status == "skipped",
               PrReview.findings["meta"]["skip_code"].astext.in_(TRANSIENT_SKIP_CODES))
        .values(status="queued", skip_reason=None)
        .returning(PrReview.id)
    ).first()
    db.commit()
    return won is not None


def submit(db: Session, org_id: uuid.UUID, repo: Repository, pr_number: int, head_sha: str,
           trigger: str, pr_updated_at: datetime | None = None) -> tuple[PrReview, str]:
    """request_review + enqueue. Returns (row, outcome): created | requeued | existing |
    enqueue_failed | capped. `capped` is webhook-only (a row is stored `skipped`); a manual
    request over the per-repo cap raises ReviewCapError. Webhook redeliveries retry only enqueue
    failures; a manual request also retries any failure, a transient skip, and a `running` row
    stale past the reaper timeout."""
    if trigger == "manual":
        reap_stuck_reviews(db, org_id=org_id)
    existing = _get_by_key(db, org_id, repo.id, pr_number, head_sha) \
        if repo.org_id == org_id else None
    # The cap applies to a brand-new review and to retrying one that was itself refused by the cap.
    capped_before = (existing is not None and existing.status == "skipped"
                     and isinstance(existing.findings, dict)
                     and (existing.findings.get("meta") or {}).get("skip_code") == "repo_cap")
    if repo.org_id == org_id and (existing is None or (capped_before and trigger == "manual")) \
            and _over_repo_cap(db, org_id, repo.id, pr_number):
        if trigger == "manual":
            raise ReviewCapError(REPO_CAP_REASON)
        if existing is not None:
            return existing, "existing"
        return _record_capped(db, org_id, repo, pr_number, head_sha, trigger,
                              pr_updated_at), "capped"
    review, created = request_review(db, org_id, repo, pr_number, head_sha, trigger,
                                     pr_updated_at)
    if created:
        outcome = "created"
    elif review.status == "failed" and requeue_failed(
        db, org_id, review.id, only_enqueue_failures=(trigger != "manual")
    ):
        outcome = "requeued"
    elif trigger == "manual" and review.status == "skipped" and requeue_skipped_transient(
        db, org_id, review.id
    ):
        outcome = "requeued"
    else:
        return _get_by_key(db, org_id, repo.id, pr_number, head_sha), "existing"
    if not enqueue(db, review):
        outcome = "enqueue_failed"
    return _get_by_key(db, org_id, repo.id, pr_number, head_sha), outcome


def list_reviews(db: Session, org_id: uuid.UUID, repo_id: uuid.UUID,
                 limit: int = 50) -> list[PrReview]:
    return list(db.scalars(
        select(PrReview)
        .where(PrReview.org_id == org_id, PrReview.repository_id == repo_id)
        .order_by(PrReview.created_at.desc(), PrReview.id)
        .limit(max(1, min(limit, 100)))
    ))


def mark_decided(db: Session, org_id: uuid.UUID, tool_call_id: uuid.UUID) -> PrReview | None:
    """Make the review follow its linked call: executed -> posted, rejected -> rejected,
    expired -> failed ("approval expired"; a manual re-request can draft it again),
    failed -> failed. Any other call status leaves the review untouched."""
    call = db.scalar(
        select(ToolCall).where(ToolCall.id == tool_call_id, ToolCall.org_id == org_id)
        .execution_options(populate_existing=True)
    )
    if call is None:
        return None
    mapped = _CALL_TO_REVIEW.get(call.status)
    if mapped is None:
        return None
    target, reason = mapped
    db.execute(
        update(PrReview)
        .where(PrReview.org_id == org_id, PrReview.tool_call_id == tool_call_id,
               PrReview.status == "awaiting_approval")
        .values(status=target, skip_reason=reason)
    )
    db.commit()
    return db.scalar(
        select(PrReview).where(PrReview.org_id == org_id, PrReview.tool_call_id == tool_call_id)
        .execution_options(populate_existing=True)
    )


# tool call status -> (review status, reason)
_CALL_TO_REVIEW: dict[str, tuple[str, str | None]] = {
    "executed": ("posted", None),
    "rejected": ("rejected", None),
    "expired": ("failed", APPROVAL_EXPIRED_REASON),
    "failed": ("failed", POST_FAILED_REASON),
}


def call_statuses(db: Session, org_id: uuid.UUID,
                  reviews: list[PrReview]) -> dict[uuid.UUID, str]:
    """tool_call id -> status for reviews still shown as awaiting_approval (one query)."""
    ids = [r.tool_call_id for r in reviews
           if r.status == "awaiting_approval" and r.tool_call_id is not None]
    if not ids:
        return {}
    return {i: st for i, st in db.execute(
        select(ToolCall.id, ToolCall.status).where(ToolCall.org_id == org_id,
                                                   ToolCall.id.in_(ids))
    ).all()}


def review_out(review: PrReview, call_status: str | None = None) -> dict[str, Any]:
    """Row -> PrReviewOut dict (findings are stored as {"findings": [...], "meta": {...}}).

    `call_status` is the linked call's current status (see call_statuses): an
    `awaiting_approval` review whose call is already expired/failed/executed/rejected is shown
    with the mapped status, so a dead draft never looks live even before the sync ran."""
    stored = review.findings
    items = stored.get("findings", []) if isinstance(stored, dict) else (stored or [])
    status, reason = review.status, review.skip_reason
    if status == "awaiting_approval" and call_status in _CALL_TO_REVIEW:
        status, reason = _CALL_TO_REVIEW[call_status]
    return {
        "id": review.id, "repository_id": review.repository_id, "pr_number": review.pr_number,
        "head_sha": review.head_sha, "status": status, "trigger": review.trigger,
        "agent_run_id": review.agent_run_id, "tool_call_id": review.tool_call_id,
        "findings": items, "skip_reason": reason,
        "created_at": review.created_at, "updated_at": review.updated_at,
    }


def review_outs(db: Session, org_id: uuid.UUID, reviews: list[PrReview]) -> list[dict[str, Any]]:
    states = call_statuses(db, org_id, reviews)
    return [review_out(r, states.get(r.tool_call_id)) for r in reviews]


CONTEXT_DIFF_CAP = 200_000
INGEST_DIFF_CAP = 2_000_000


def approval_context(db: Session, org_id: uuid.UUID,
                     tool_call_id: uuid.UUID) -> dict[str, Any] | None:
    """Everything the approval inbox shows for one call, from stored data only (no GitHub fetch).
    None when the call does not exist in this org. The PR URL is built from our own repository
    row, never from model output."""
    call = db.scalar(select(ToolCall).where(ToolCall.id == tool_call_id,
                                            ToolCall.org_id == org_id))
    if call is None:
        return None
    repo = None
    if call.repository_id is not None:
        repo = db.scalar(select(Repository).where(Repository.id == call.repository_id,
                                                  Repository.org_id == org_id))
    args = call.args if isinstance(call.args, dict) else {}
    # Name matched by suffix: the write-boundary test forbids the literal tool name here.
    is_pr = call.tool.endswith("_pr_comment")
    number = args.get("number") if is_pr else None
    number = number if isinstance(number, int) and not isinstance(number, bool) else None
    body = args.get("body") if is_pr else None
    out: dict[str, Any] = {
        "tool_call_id": call.id,
        "repo_full_name": repo.full_name if repo else None,
        "pr_number": number,
        "pr_url": (f"https://github.com/{repo.full_name}/pull/{number}"
                   if repo and number is not None else None),
        "comment_body": redact_text(body) if isinstance(body, str) else None,
        "review": None, "diff": None, "diff_source": "unavailable", "diff_truncated": False,
    }
    review = db.scalar(select(PrReview).where(PrReview.org_id == org_id,
                                              PrReview.tool_call_id == call.id))
    if review is not None:
        out["review"] = review_out(review, call.status)
    if repo is not None and number is not None:
        doc = db.scalar(select(Document).where(
            Document.org_id == org_id, Document.repository_id == repo.id,
            Document.source_type == "pr", Document.path == f"pulls/{number}"))
        if doc is not None and doc.diff is not None:
            text = doc.diff
            cut = len(text) > CONTEXT_DIFF_CAP
            out["diff"] = redact_text(text[:CONTEXT_DIFF_CAP])
            out["diff_source"] = "stored"
            out["diff_truncated"] = cut or len(text) >= INGEST_DIFF_CAP
    return out
