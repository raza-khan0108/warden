"""Shared LLM-call guards for agents: fail-closed privacy, daily token budget, cost estimate.

Lifted out of gateway_agent so the PR review agent applies exactly the same rules."""

from __future__ import annotations

import uuid
from decimal import Decimal
from typing import Any

from sqlalchemy.orm import Session

from app.config import get_settings
from app.services import llm_store
from app.services.llm_router import spec_of

BUDGET_MESSAGE = (
    "token_budget_exceeded: this organization's daily LLM token budget is used up; "
    "it resets at 00:00 UTC."
)


def any_private(db: Session, org_id: uuid.UUID, repo_ids: set[uuid.UUID]) -> bool:
    """Fail closed: private if the set is empty, or any repo is private or not found in the org."""
    if not repo_ids:
        return True
    privacy = llm_store.repo_privacy(db, org_id, repo_ids)
    return any(privacy.get(i, True) for i in repo_ids)


def budget_error(db: Session, org_id: uuid.UUID) -> str | None:
    budget = get_settings().org_daily_token_budget
    if budget > 0 and llm_store.usage_today(db, org_id) >= budget:
        return BUDGET_MESSAGE
    return None


def cost_estimate(router: Any) -> Decimal | None:
    """Best-effort: local providers cost nothing; no price table exists for hosted ones => None."""
    name = router.last_provider
    for p in router.providers:
        if spec_of(p).name == name and spec_of(p).data_policy == "local":
            return Decimal(0)
    return None
