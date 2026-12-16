"""Import app/evals/cases.jsonl into eval_sets / eval_cases (idempotent, org-scoped).

    python -m app.evals.loader --org <uuid> [--repo <uuid>] [--set retrieval-core]
        [--cases path] [--update] [--json]

One eval_sets row per (org_id, name); one eval_cases row per (eval_set_id, slug). Re-running is
safe: identical slugs are "unchanged", differing slugs are "changed" and left alone unless
--update (updated in place, same row id, so eval_results keep pointing at them), new slugs are
"created", slugs in the DB but not in the file are "orphaned" (reported, never deleted).
Inserts use ON CONFLICT DO NOTHING so concurrent loads cannot error or duplicate. The whole load
is one transaction. Exit codes: 0 ok, 2 bad input. Never prints question text.
"""

from __future__ import annotations

import argparse
import json
import sys
import uuid
from pathlib import Path
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert

from app.evals.retrieval import DEFAULT_CASES, CasesError, load_cases
from app.models import EvalCase, EvalSet, Organization, Repository

DEFAULT_SET = "retrieval-core"


class LoaderError(Exception):
    pass


def _expected_chunks(c: dict[str, Any]) -> list[dict[str, Any]]:
    lr = c.get("line_range")
    return [
        {
            "path": c["expected_path"],
            "symbol": c.get("expected_symbol") or None,
            "line_range": list(lr) if lr else None,
        }
    ]


def _row(c: dict[str, Any]) -> dict[str, Any]:
    return {
        "question": c["question"],
        "expected_chunks": _expected_chunks(c),
        "split": c.get("split", "tune"),
    }


def _get_or_create_set(
    db, org_id: uuid.UUID, name: str, repo_id: uuid.UUID | None
) -> EvalSet:
    db.execute(
        insert(EvalSet)
        .values(id=uuid.uuid4(), org_id=org_id, name=name, kind="retrieval", repository_id=repo_id)
        .on_conflict_do_nothing(index_elements=["org_id", "name"])
    )
    es = db.scalar(select(EvalSet).where(EvalSet.org_id == org_id, EvalSet.name == name))
    if es is None:  # pragma: no cover - conflict row vanished mid-transaction
        raise LoaderError("eval set could not be created")
    return es


def load_into_db(
    db,
    org_id: uuid.UUID,
    cases: list[dict[str, Any]],
    *,
    set_name: str = DEFAULT_SET,
    repo_id: uuid.UUID | None = None,
    update_changed: bool = False,
) -> dict[str, Any]:
    """Load already-validated cases. Commits on success, rolls back and re-raises on error."""
    try:
        if db.scalar(select(Organization.id).where(Organization.id == org_id)) is None:
            raise LoaderError(f"organization not found: {org_id}")
        if repo_id is not None and db.scalar(
            select(Repository.id).where(Repository.id == repo_id, Repository.org_id == org_id)
        ) is None:
            raise LoaderError(f"repository not found in this organization: {repo_id}")
        es = _get_or_create_set(db, org_id, set_name, repo_id)

        wanted = {c["id"]: _row(c) for c in cases}
        existing = {
            r.slug
            for r in db.scalars(
                select(EvalCase).where(EvalCase.org_id == org_id, EvalCase.eval_set_id == es.id)
            )
        }
        created: set[str] = set()
        missing = [s for s in wanted if s not in existing]
        if missing:
            res = db.execute(
                insert(EvalCase)
                .values(
                    [
                        {
                            "id": uuid.uuid4(), "org_id": org_id, "eval_set_id": es.id,
                            "slug": s, "expected_answer": None, "spec": {}, **wanted[s],
                        }
                        for s in missing
                    ]
                )
                .on_conflict_do_nothing(index_elements=["eval_set_id", "slug"])
                .returning(EvalCase.slug)
            )
            created = {r[0] for r in res}

        rows = {
            r.slug: r
            for r in db.scalars(
                select(EvalCase).where(EvalCase.org_id == org_id, EvalCase.eval_set_id == es.id)
            )
        }
        unchanged, changed, updated = [], [], []
        for slug, want in wanted.items():
            if slug in created:
                continue
            row = rows[slug]
            if (row.question, row.expected_chunks, row.split) == (
                want["question"], want["expected_chunks"], want["split"],
            ):
                unchanged.append(slug)
                continue
            changed.append(slug)
            if update_changed:
                db.execute(
                    update(EvalCase)
                    .where(EvalCase.id == row.id, EvalCase.org_id == org_id)
                    .values(**want)
                )
                updated.append(slug)
        orphaned = sorted(set(rows) - set(wanted))
        db.commit()
    except BaseException:
        db.rollback()
        raise
    return {
        "set": set_name,
        "created": len(created),
        "unchanged": len(unchanged),
        "changed": len(changed),
        "updated": len(updated),
        "orphaned": len(orphaned),
        "changed_slugs": sorted(changed),
        "orphaned_slugs": orphaned,
    }


def load_file(
    db,
    org_id: uuid.UUID,
    path: Path | str = DEFAULT_CASES,
    **kw: Any,
) -> dict[str, Any]:
    """Parse + validate (CasesError on bad input, nothing written), then load."""
    return load_into_db(db, org_id, load_cases(path), **kw)


def load_cases_from_db(
    db, org_id: uuid.UUID, set_name: str = DEFAULT_SET
) -> list[dict[str, Any]]:
    """Cases in the dict shape retrieval.run expects. Org-scoped; [] if the set is missing."""
    rows = db.execute(
        select(EvalCase)
        .join(
            EvalSet, (EvalSet.id == EvalCase.eval_set_id) & (EvalSet.org_id == EvalCase.org_id)
        )
        .where(EvalSet.org_id == org_id, EvalSet.name == set_name, EvalCase.org_id == org_id)
        .order_by(EvalCase.created_at, EvalCase.slug)
    ).scalars()
    out = []
    for r in rows:
        ch = (r.expected_chunks or [{}])[0]
        out.append(
            {
                "id": r.slug,
                "question": r.question,
                "expected_path": ch.get("path"),
                "expected_symbol": ch.get("symbol"),
                "line_range": ch.get("line_range"),
                "split": r.split,
            }
        )
    return out


def format_summary(s: dict[str, Any]) -> str:
    lines = [f"eval set: {s['set']}"]
    for k in ("created", "unchanged", "changed", "updated", "orphaned"):
        lines.append(f"  {k:<10} {s[k]}")
    if s["changed_slugs"] and not s["updated"]:
        lines.append("changed (not updated, pass --update): " + ", ".join(s["changed_slugs"]))
    if s["orphaned_slugs"]:
        lines.append("orphaned (not in file, kept): " + ", ".join(s["orphaned_slugs"]))
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m app.evals.loader", description=__doc__)
    ap.add_argument("--org", required=True, type=uuid.UUID, help="organization uuid")
    ap.add_argument("--repo", type=uuid.UUID, help="repository uuid (must be in --org)")
    ap.add_argument("--set", dest="set_name", default=DEFAULT_SET)
    ap.add_argument("--cases", default=str(DEFAULT_CASES))
    ap.add_argument("--update", action="store_true", help="overwrite changed cases in place")
    ap.add_argument("--json", action="store_true", help="emit JSON instead of a table")
    args = ap.parse_args(argv)

    from app.db import SessionLocal

    try:
        with SessionLocal() as db:
            summary = load_file(
                db, args.org, args.cases, set_name=args.set_name, repo_id=args.repo,
                update_changed=args.update,
            )
    except (CasesError, LoaderError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    print(json.dumps(summary, indent=2) if args.json else format_summary(summary))
    return 0


if __name__ == "__main__":
    sys.exit(main())
