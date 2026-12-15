"""Org-scoped persistence for the LLM router: response cache, daily token usage, privacy lookup.

Every query filters by org_id.
"""
from __future__ import annotations

import uuid
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.models import LLMCache, OrgTokenUsage, Repository


def _now() -> datetime:
    return datetime.now(UTC)


def cache_get(db: Session, org_id: uuid.UUID, key: str) -> LLMCache | None:
    """Unexpired cache entry for this org, else None."""
    return db.scalar(
        select(LLMCache).where(
            LLMCache.org_id == org_id, LLMCache.cache_key == key, LLMCache.expires_at > _now()
        )
    )


def cache_put(db: Session, org_id: uuid.UUID, key: str, provider: str, model: str,
              response: str, in_tok: int, out_tok: int, ttl_seconds: int) -> None:
    """Upsert (org_id, key); refreshes the response and expiry of an existing entry."""
    now = _now()
    vals = dict(
        provider=provider, model=model, response=response, input_tokens=in_tok,
        output_tokens=out_tok, created_at=now, expires_at=now + timedelta(seconds=ttl_seconds),
    )
    stmt = insert(LLMCache).values(id=uuid.uuid4(), org_id=org_id, cache_key=key, **vals)
    db.execute(stmt.on_conflict_do_update(constraint="uq_llm_cache_org_key", set_=vals))
    db.commit()


def usage_today(db: Session, org_id: uuid.UUID) -> int:
    """Total (input + output) tokens this org has used today (UTC)."""
    row = db.execute(
        select(OrgTokenUsage.input_tokens, OrgTokenUsage.output_tokens).where(
            OrgTokenUsage.org_id == org_id, OrgTokenUsage.day == _now().date()
        )
    ).first()
    return int(row[0] + row[1]) if row else 0


def add_usage(db: Session, org_id: uuid.UUID, in_tok: int, out_tok: int) -> None:
    """Atomic increment of today's counters (INSERT ... ON CONFLICT DO UPDATE)."""
    stmt = insert(OrgTokenUsage).values(
        id=uuid.uuid4(), org_id=org_id, day=_now().date(),
        input_tokens=max(in_tok, 0), output_tokens=max(out_tok, 0), updated_at=_now(),
    )
    db.execute(stmt.on_conflict_do_update(
        constraint="uq_org_token_usage_org_day",
        set_={
            "input_tokens": OrgTokenUsage.input_tokens + stmt.excluded.input_tokens,
            "output_tokens": OrgTokenUsage.output_tokens + stmt.excluded.output_tokens,
            "updated_at": _now(),
        },
    ))
    db.commit()


def repo_privacy(db: Session, org_id: uuid.UUID,
                 repository_ids: Iterable[uuid.UUID]) -> dict[uuid.UUID, bool]:
    """{repo_id: is_private} for repos in this org. Ids not found in the org are absent;
    callers must treat missing ids as private (fail closed)."""
    ids = list(set(repository_ids))
    if not ids:
        return {}
    rows = db.execute(
        select(Repository.id, Repository.is_private).where(
            Repository.org_id == org_id, Repository.id.in_(ids)
        )
    ).all()
    return {rid: bool(p) for rid, p in rows}
