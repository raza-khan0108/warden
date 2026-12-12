"""Retrieval eval: does the right chunk show up in the top-k of hybrid_search?

    python -m app.evals.retrieval --org <uuid> [--repo <uuid>] [--k 5] [--cases path] [--json]

Read-only (SELECTs through hybrid_search). Never prints chunk text.
"""

from __future__ import annotations

import argparse
import json
import sys
import uuid
from pathlib import Path
from typing import Any

from app.services.search import EmbeddingMismatchError, SearchError, SearchHit, hybrid_search

DEFAULT_CASES = Path(__file__).with_name("cases.jsonl")


class CasesError(Exception):
    pass


def load_cases(path: Path | str = DEFAULT_CASES) -> list[dict[str, Any]]:
    p = Path(path)
    if not p.is_file():
        raise CasesError(f"cases file not found: {p}")
    cases: list[dict[str, Any]] = []
    seen: set[str] = set()
    for n, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            c = json.loads(line)
        except json.JSONDecodeError as e:
            raise CasesError(f"{p}:{n}: invalid JSON ({e.msg})") from None
        if not isinstance(c, dict):
            raise CasesError(f"{p}:{n}: case must be an object")
        for key in ("id", "question", "expected_path"):
            if not isinstance(c.get(key), str) or not c[key].strip():
                raise CasesError(f"{p}:{n}: missing or empty '{key}'")
        sym = c.get("expected_symbol")
        if sym is not None and not isinstance(sym, str):
            raise CasesError(f"{p}:{n}: 'expected_symbol' must be a string")
        lr = c.get("line_range")
        if lr is not None and not (
            isinstance(lr, list)
            and len(lr) == 2
            and all(isinstance(x, int) for x in lr)
            and lr[0] <= lr[1]
        ):
            raise CasesError(f"{p}:{n}: 'line_range' must be [start, end]")
        if c["id"] in seen:
            raise CasesError(f"{p}:{n}: duplicate id '{c['id']}'")
        seen.add(c["id"])
        cases.append(c)
    if not cases:
        raise CasesError(f"no cases in {p}")
    return cases


def matches(case: dict[str, Any], hit: SearchHit) -> bool:
    """Path equal AND (symbol equal when given) AND (line overlap when given)."""
    if hit.path != case["expected_path"]:
        return False
    sym = case.get("expected_symbol")
    if sym and hit.symbol != sym:
        return False
    lr = case.get("line_range")
    if lr and not (hit.start_line <= lr[1] and hit.end_line >= lr[0]):
        return False
    return True


def first_hit_rank(case: dict[str, Any], hits: list[SearchHit]) -> int | None:
    for i, h in enumerate(hits, 1):
        if matches(case, h):
            return i
    return None


def run(
    db,
    org_id: uuid.UUID,
    cases: list[dict[str, Any]],
    *,
    k: int = 5,
    repo_id: uuid.UUID | None = None,
    embedder=None,
) -> dict[str, Any]:
    results = []
    for c in cases:
        hits = hybrid_search(
            db, org_id, c["question"], k=k, repository_id=repo_id, embedder=embedder
        )
        rank = first_hit_rank(c, hits)
        results.append(
            {
                "id": c["id"],
                "hit": rank is not None,
                "rank": rank,
                "top1_path": hits[0].path if hits else None,
            }
        )
    n = len(results)
    n_hit = sum(r["hit"] for r in results)
    mrr = sum(1 / r["rank"] for r in results if r["rank"]) / n if n else 0.0
    return {
        "k": k,
        "n": n,
        "hits": n_hit,
        "hit_rate": n_hit / n if n else 0.0,
        "mrr": mrr,
        "results": results,
    }


def format_report(rep: dict[str, Any]) -> str:
    w = max([len(r["id"]) for r in rep["results"]] + [2])
    lines = [f"{'id':<{w}}  result  rank  top-1 path"]
    for r in rep["results"]:
        lines.append(
            f"{r['id']:<{w}}  {'HIT ' if r['hit'] else 'MISS'}    "
            f"{r['rank'] if r['rank'] else '-':<4}  {r['top1_path'] or '-'}"
        )
    lines.append(
        f"retrieval hit rate @{rep['k']}: {rep['hits']}/{rep['n']} = {rep['hit_rate'] * 100:.1f}%"
    )
    lines.append(f"MRR @{rep['k']}: {rep['mrr']:.3f}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m app.evals.retrieval", description=__doc__)
    ap.add_argument("--org", required=True, type=uuid.UUID, help="organization uuid")
    ap.add_argument("--repo", type=uuid.UUID, help="restrict to one repository uuid")
    ap.add_argument("--k", type=int, default=5)
    ap.add_argument("--cases", default=str(DEFAULT_CASES))
    ap.add_argument("--json", action="store_true", help="emit JSON instead of a table")
    args = ap.parse_args(argv)
    if args.k < 1:
        print("error: --k must be >= 1", file=sys.stderr)
        return 2
    try:
        cases = load_cases(args.cases)
    except CasesError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2

    from app.db import SessionLocal
    from app.services.embeddings import ConfigError, EmbeddingError, get_embedder

    try:
        embedder = get_embedder()
        with SessionLocal() as db:
            rep = run(db, args.org, cases, k=args.k, repo_id=args.repo, embedder=embedder)
    except EmbeddingMismatchError as e:
        print(f"error: {e.detail}", file=sys.stderr)
        return 2
    except SearchError as e:
        print(f"error: {e.detail}", file=sys.stderr)
        return 2
    except (ConfigError, EmbeddingError) as e:
        print(f"error: embedder unavailable: {e}", file=sys.stderr)
        return 2
    print(json.dumps(rep, indent=2) if args.json else format_report(rep))
    return 0


if __name__ == "__main__":
    sys.exit(main())
