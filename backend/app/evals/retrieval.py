"""Retrieval eval: does the right chunk show up in the top-k of hybrid_search?

    python -m app.evals.retrieval --org <uuid> [--repo <uuid>] [--k 5] [--cases path] [--json]
        [--split tune|heldout|all] [--ks 1,3,5,10] [--rrf-k N] [--vec-weight W] [--fts-weight W]
        [--rerank|--no-rerank]

Cases carry `split`: "tune" (may be used to pick settings) or "heldout" (written from the repo
code, never used for tuning; only report it). Reports recall@k for each k in --ks plus MRR.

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


def load_cases(
    path: Path | str = DEFAULT_CASES, *, allow_refusal: bool = False
) -> list[dict[str, Any]]:
    """Parse and validate a cases file. `allow_refusal` (chat sets only) lets a case set
    `"expect_refusal": true` and then it must NOT carry an expected_path."""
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
        refusal = c.get("expect_refusal")
        if refusal is not None and not isinstance(refusal, bool):
            raise CasesError(f"{p}:{n}: 'expect_refusal' must be true or false")
        if refusal and not allow_refusal:
            raise CasesError(f"{p}:{n}: 'expect_refusal' is only allowed in a chat set")
        if refusal and c.get("expected_path") is not None:
            raise CasesError(f"{p}:{n}: an expect_refusal case must not have 'expected_path'")
        for key in ("id", "question") if refusal else ("id", "question", "expected_path"):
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
        if c.get("split", "tune") not in ("tune", "heldout"):
            raise CasesError(f"{p}:{n}: 'split' must be 'tune' or 'heldout'")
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


def select_split(cases: list[dict[str, Any]], split: str) -> list[dict[str, Any]]:
    if split == "all":
        return list(cases)
    return [c for c in cases if c.get("split", "tune") == split]


def run(
    db,
    org_id: uuid.UUID,
    cases: list[dict[str, Any]],
    *,
    k: int = 5,
    ks: tuple[int, ...] | None = None,
    repo_id: uuid.UUID | None = None,
    embedder=None,
    search_opts: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Run every case once at max(ks + k) and score recall@each-k and MRR@k (MRR over top-k)."""
    ks = tuple(sorted(set(ks or ()) | {k}))
    top = max(ks)
    results = []
    for c in cases:
        hits = hybrid_search(
            db, org_id, c["question"], k=top, repository_id=repo_id, embedder=embedder,
            **(search_opts or {}),
        )
        rank = first_hit_rank(c, hits)
        results.append(
            {
                "id": c["id"],
                "split": c.get("split", "tune"),
                "hit": rank is not None and rank <= k,
                "rank": rank if rank is not None and rank <= k else None,
                "full_rank": rank,
                "top1_path": hits[0].path if hits else None,
            }
        )
    return {**summarize(results, k, ks), "results": results}


def summarize(results: list[dict[str, Any]], k: int, ks: tuple[int, ...]) -> dict[str, Any]:
    """Aggregate per-case results: hit rate @k, MRR over top-k, recall@each-k (shared scoring)."""
    n = len(results)
    n_hit = sum(r["hit"] for r in results)
    mrr = sum(1 / r["rank"] for r in results if r["rank"]) / n if n else 0.0
    recall = {
        str(x): (
            sum(1 for r in results if r["full_rank"] and r["full_rank"] <= x) / n if n else 0.0
        )
        for x in ks
    }
    return {
        "k": k,
        "n": n,
        "hits": n_hit,
        "hit_rate": n_hit / n if n else 0.0,
        "mrr": mrr,
        "recall": recall,
    }


def format_report(rep: dict[str, Any]) -> str:
    w = max([len(r["id"]) for r in rep["results"]] + [2])
    lines = [f"{'id':<{w}}  result  rank  top-1 path"]
    for r in rep["results"]:
        lines.append(
            f"{r['id']:<{w}}  {'HIT ' if r['hit'] else 'MISS'}    "
            f"{r['rank'] if r['rank'] else '-':<4}  {r['top1_path'] or '-'}"
        )
    if rep.get("recall"):
        lines.append(
            "recall " + "  ".join(f"@{x}={v * 100:.1f}%" for x, v in rep["recall"].items())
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
    ap.add_argument("--split", choices=("tune", "heldout", "all"), default="all")
    ap.add_argument("--ks", default="1,3,5,10", help="comma separated k values for recall@k")
    ap.add_argument("--rrf-k", type=int)
    ap.add_argument("--vec-weight", type=float)
    ap.add_argument("--fts-weight", type=float)
    ap.add_argument("--rerank", action=argparse.BooleanOptionalAction, default=None)
    ap.add_argument("--json", action="store_true", help="emit JSON instead of a table")
    args = ap.parse_args(argv)
    if args.k < 1:
        print("error: --k must be >= 1", file=sys.stderr)
        return 2
    try:
        cases = select_split(load_cases(args.cases), args.split)
        ks = tuple(int(x) for x in args.ks.split(",") if x.strip())
    except (CasesError, ValueError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    opts: dict[str, Any] = {}
    if args.rrf_k is not None:
        opts["rrf_k"] = args.rrf_k
    if args.vec_weight is not None:
        opts["vec_weight"] = args.vec_weight
    if args.fts_weight is not None:
        opts["fts_weight"] = args.fts_weight
    if args.rerank is not None:
        opts["rerank"] = args.rerank

    from app.db import SessionLocal
    from app.services.embeddings import ConfigError, EmbeddingError, get_embedder

    try:
        embedder = get_embedder()
        with SessionLocal() as db:
            rep = run(db, args.org, cases, k=args.k, ks=ks, repo_id=args.repo,
                      embedder=embedder, search_opts=opts)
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
