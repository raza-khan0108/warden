"""Retrieval eval runner: scores an eval set from the DB and persists the run.

    python -m app.evals.runner --org <uuid> [--repo <uuid>] [--set retrieval-core]
        [--split tune|heldout|all] [--ks 1,3,5,10] [--k 5] [--code-sha <sha>] [--json]
        [--compare previous] [--allow-fake]

Reads cases with loader.load_cases_from_db and scores them with the same functions the file-based
retrieval eval uses (retrieval.run / matches / first_hit_rank), so numbers are identical. Writes one
eval_runs row (committed as 'running' before scoring, then 'completed' or 'failed') and one
eval_results row per case. Never stores or prints chunk text. Exit codes: 0 ok, 2 bad input or
config, 1 run failed.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select

from app.evals import retrieval
from app.evals.loader import DEFAULT_SET, load_cases_from_db
from app.mcp.redact import redact_exception
from app.models import EvalCase, EvalResult, EvalRun, EvalSet, Organization, Repository
from app.services import search as search_mod
from app.services.search import EmbeddingMismatchError, SearchError

SPLITS = ("tune", "heldout")


class RunnerError(Exception):
    """Bad input or configuration (exit 2). Nothing is scored."""


class RunFailed(Exception):
    """The run started and then failed (exit 1); the eval_runs row is marked 'failed'."""

    def __init__(self, message: str, run_id: uuid.UUID | None = None):
        super().__init__(message)
        self.run_id = run_id


def build_stamp(
    *,
    code_sha: str | None,
    indexed_shas: list[str | None] | tuple[str | None, ...],
    embedder_name: str,
    embedder_model: str,
    embedder_dim: int,
    rrf_k: int,
    vec_weight: float,
    fts_weight: float,
    rerank: bool,
    chat_prompt_version: str,
    pr_review_prompt_version: str,
    set_name: str,
    split: str,
    ks: tuple[int, ...] | list[int],
    k: int,
    n_cases: int,
    chat: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], str]:
    """Pure. Returns (config jsonb, one-line agent_version). Deterministic, no secrets.
    `chat` (chat runner only): provider chain, prompt version and chat search params; goes to
    config['chat'] and is appended to the one-line version."""
    code = (code_sha or "").strip() or "unknown"
    indexed = sorted({s for s in indexed_shas if s})
    config = {
        "code_sha": code,
        "indexed_sha": indexed,
        "embedder": {"name": embedder_name, "model": embedder_model, "dim": embedder_dim},
        "search": {
            "rrf_k": rrf_k, "vec_weight": vec_weight, "fts_weight": fts_weight, "rerank": rerank,
        },
        "prompts": {"chat": chat_prompt_version, "pr_review": pr_review_prompt_version},
        "set": set_name,
        "split": split,
        "ks": sorted(set(ks)),
        "k": k,
        "n_cases": n_cases,
    }
    if chat is not None:
        config["chat"] = chat
    idx = ",".join(s[:12] for s in indexed) or "none"
    line = (
        f"code={code[:12]} idx={idx} emb={embedder_name}/{embedder_model}/{embedder_dim} "
        f"rrf={rrf_k} vw={vec_weight} fw={fts_weight} rerank={'on' if rerank else 'off'} "
        f"chat=v{chat_prompt_version} pr=v{pr_review_prompt_version}"
    )
    if chat is not None:
        line += (
            f" llm={'>'.join(chat.get('providers') or []) or 'none'} top_k={chat.get('top_k')} "
            f"max_dist={chat.get('max_distance')} max_out={chat.get('max_answer_tokens')}"
        )
    return config, line


def _embedder_fields(embedder) -> tuple[str, str, int]:
    name = embedder.name
    model = getattr(embedder, "model_id", None) or getattr(embedder, "model", None) or name
    if not isinstance(model, str):  # bound-method style aliases are properties; be defensive
        model = name
    return name, model, int(embedder.dim)


def _redact_err(e: BaseException) -> str:
    return redact_exception(e)


def _scoped_set(db, org_id: uuid.UUID, set_name: str, kind: str = "retrieval") -> EvalSet:
    if db.scalar(select(Organization.id).where(Organization.id == org_id)) is None:
        raise RunnerError(f"organization not found: {org_id}")
    es = db.scalar(select(EvalSet).where(EvalSet.org_id == org_id, EvalSet.name == set_name))
    if es is None:
        raise RunnerError(f"eval set not found in this organization: {set_name!r}")
    if es.kind != kind:
        raise RunnerError(f"eval set {set_name!r} has kind {es.kind!r}, expected {kind!r}")
    return es


def _indexed_shas(db, org_id: uuid.UUID, repo_id: uuid.UUID | None) -> list[str | None]:
    q = select(Repository.last_indexed_sha).where(Repository.org_id == org_id)
    if repo_id is not None:
        q = q.where(Repository.id == repo_id)
    return list(db.scalars(q.distinct()))


def run_eval(
    db,
    org_id: uuid.UUID,
    *,
    set_name: str = DEFAULT_SET,
    repo_id: uuid.UUID | None = None,
    split: str = "all",
    ks: tuple[int, ...] = (1, 3, 5, 10),
    k: int = 5,
    code_sha: str | None = None,
    embedder=None,
    allow_fake: bool = False,
) -> dict[str, Any]:
    """Score the set, persist the run, return {run_id, status, summary, report}."""
    if k < 1 or any(x < 1 for x in ks):
        raise RunnerError("k and every --ks value must be >= 1")
    if split not in (*SPLITS, "all"):
        raise RunnerError(f"unknown split {split!r}")
    es = _scoped_set(db, org_id, set_name)
    if repo_id is not None and db.scalar(
        select(Repository.id).where(Repository.id == repo_id, Repository.org_id == org_id)
    ) is None:
        raise RunnerError(f"repository not found in this organization: {repo_id}")
    cases = retrieval.select_split(load_cases_from_db(db, org_id, set_name), split)
    if not cases:
        raise RunnerError(f"no cases to run in set {set_name!r} for split {split!r}")

    if embedder is None:
        from app.services.embeddings import ConfigError, EmbeddingError, get_embedder

        try:
            embedder = get_embedder()
        except (ConfigError, EmbeddingError) as e:
            raise RunnerError(f"embedder unavailable: {e}") from None
    if embedder.name.startswith("fake") and not allow_fake:
        raise RunnerError(
            f"embedder {embedder.name!r} is a fake: scores would be meaningless "
            "(pass --allow-fake to run anyway)"
        )

    from app.agents.pr_review import PROMPT_VERSION as PR_PROMPT
    from app.config import get_settings
    from app.services.chat import PROMPT_VERSION as CHAT_PROMPT

    ename, emodel, edim = _embedder_fields(embedder)
    ks = tuple(sorted(set(ks) | {k}))
    config, agent_version = build_stamp(
        code_sha=code_sha or os.environ.get("WARDEN_GIT_SHA"),
        indexed_shas=_indexed_shas(db, org_id, repo_id),
        embedder_name=ename, embedder_model=emodel, embedder_dim=edim,
        rrf_k=search_mod.RRF_K, vec_weight=search_mod.VEC_WEIGHT,
        fts_weight=search_mod.FTS_WEIGHT, rerank=bool(get_settings().rerank_enabled),
        chat_prompt_version=CHAT_PROMPT, pr_review_prompt_version=PR_PROMPT,
        set_name=set_name, split=split, ks=ks, k=k, n_cases=len(cases),
    )
    case_ids = {
        r.slug: r.id
        for r in db.scalars(
            select(EvalCase).where(EvalCase.org_id == org_id, EvalCase.eval_set_id == es.id)
        )
    }

    run = EvalRun(
        org_id=org_id, eval_set_id=es.id, agent_version=agent_version, status="running",
        config=config, summary={},
    )
    db.add(run)
    db.commit()  # visible as 'running' before any scoring
    run_id = run.id

    try:
        results: list[dict[str, Any]] = []
        errors: dict[str, str] = {}
        for c in cases:
            try:
                rep = retrieval.run(
                    db, org_id, [c], k=k, ks=ks, repo_id=repo_id, embedder=embedder
                )
                results.append(rep["results"][0])
            except EmbeddingMismatchError:
                raise  # same for every case: a config problem, fail the run
            except SearchError as e:
                db.rollback()
                errors[c["id"]] = _redact_err(e)
                results.append({
                    "id": c["id"], "split": c.get("split", "tune"), "hit": False, "rank": None,
                    "full_rank": None, "top1_path": None,
                })
        summary = {
            **retrieval.summarize(results, k, ks),
            "split": split,
            "per_split": {
                s: {
                    key: val
                    for key, val in retrieval.summarize(
                        [r for r in results if r["split"] == s], k, ks
                    ).items()
                    if key != "k"
                }
                for s in SPLITS
                if any(r["split"] == s for r in results)
            },
            "errors": len(errors),
        }
        for r in results:
            db.add(EvalResult(
                org_id=org_id, eval_run_id=run_id, eval_case_id=case_ids[r["id"]],
                retrieval_hit=r["hit"], rank=r["rank"], faithfulness_score=None,
                answer_excerpt=None, error=errors.get(r["id"]),
                judge={"retrieval": {
                    "full_rank": r["full_rank"], "top1_path": r["top1_path"], "split": r["split"],
                }},
            ))
        run_row = db.get(EvalRun, run_id)
        run_row.status = "completed"
        run_row.finished_at = datetime.now(UTC)
        run_row.summary = summary
        db.commit()
    except BaseException as e:
        db.rollback()
        msg = _redact_err(e)
        try:
            row = db.get(EvalRun, run_id)
            if row is not None and row.org_id == org_id:
                row.status = "failed"
                row.finished_at = datetime.now(UTC)
                row.summary = {"error": msg}
                db.commit()
        except Exception:  # pragma: no cover - best effort; keep the original failure
            db.rollback()
        if isinstance(e, (KeyboardInterrupt, SystemExit)):
            raise
        if isinstance(e, EmbeddingMismatchError):
            raise RunnerError(e.detail) from None
        raise RunFailed(msg, run_id) from None

    report = {**summary, "results": results}
    return {"run_id": run_id, "status": "completed", "summary": summary, "report": report,
            "config": config}


def previous_run(db, org_id: uuid.UUID, run_id: uuid.UUID) -> EvalRun | None:
    """Latest completed run of the same set, org and split that started before this one."""
    cur = db.scalar(select(EvalRun).where(EvalRun.id == run_id, EvalRun.org_id == org_id))
    if cur is None:
        return None
    split = (cur.config or {}).get("split")
    q = (
        select(EvalRun)
        .where(
            EvalRun.org_id == org_id, EvalRun.eval_set_id == cur.eval_set_id,
            EvalRun.status == "completed", EvalRun.started_at < cur.started_at,
            EvalRun.id != cur.id,
        )
        .order_by(EvalRun.started_at.desc(), EvalRun.id)
    )
    for r in db.scalars(q):
        if (r.config or {}).get("split") == split:
            return r
    return None


def _hits_by_slug(db, org_id: uuid.UUID, run_id: uuid.UUID) -> dict[str, bool]:
    rows = db.execute(
        select(EvalCase.slug, EvalResult.retrieval_hit)
        .join(EvalResult, (EvalResult.eval_case_id == EvalCase.id)
              & (EvalResult.org_id == EvalCase.org_id))
        .where(EvalResult.org_id == org_id, EvalResult.eval_run_id == run_id,
               EvalCase.org_id == org_id)
    )
    return {s: bool(h) for s, h in rows}


def compare(db, org_id: uuid.UUID, run_id: uuid.UUID) -> dict[str, Any] | None:
    cur = db.scalar(select(EvalRun).where(EvalRun.id == run_id, EvalRun.org_id == org_id))
    prev = previous_run(db, org_id, run_id)
    if cur is None or prev is None:
        return None
    cs, ps = cur.summary or {}, prev.summary or {}
    deltas: dict[str, float] = {
        "hit_rate": cs.get("hit_rate", 0.0) - ps.get("hit_rate", 0.0),
        "mrr": cs.get("mrr", 0.0) - ps.get("mrr", 0.0),
    }
    for kk, v in (cs.get("recall") or {}).items():
        if kk in (ps.get("recall") or {}):
            deltas[f"recall@{kk}"] = v - ps["recall"][kk]
    now, before = _hits_by_slug(db, org_id, cur.id), _hits_by_slug(db, org_id, prev.id)
    gained = sorted(s for s in now if s in before and now[s] and not before[s])
    lost = sorted(s for s in now if s in before and before[s] and not now[s])
    cc, pc = cur.config or {}, prev.config or {}
    differs = [
        key for key, a, b in (
            ("indexed_sha", cc.get("indexed_sha"), pc.get("indexed_sha")),
            ("embedder", cc.get("embedder"), pc.get("embedder")),
            ("search params", cc.get("search"), pc.get("search")),
        ) if a != b
    ]
    return {
        "previous_run_id": str(prev.id), "previous_agent_version": prev.agent_version,
        "deltas": deltas, "gained": gained, "lost": lost, "stamp_differs": differs,
        "comparable": not differs,
    }


def format_compare(c: dict[str, Any] | None) -> str:
    if c is None:
        return "compare: no previous completed run of this set/split to compare against"
    lines = [f"compare vs previous run {c['previous_run_id']} ({c['previous_agent_version']})"]
    for name, d in c["deltas"].items():
        lines.append(f"  {name:<12} {d * 100:+.1f} pts")
    if c["gained"]:
        lines.append("  now hit: " + ", ".join(c["gained"]))
    if c["lost"]:
        lines.append("  now miss: " + ", ".join(c["lost"]))
    if not c["gained"] and not c["lost"]:
        lines.append("  no case flipped")
    if c["stamp_differs"]:
        lines.append(
            "WARNING: stamps differ in " + ", ".join(c["stamp_differs"])
            + "; scores are not directly comparable"
        )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m app.evals.runner", description=__doc__)
    ap.add_argument("--org", required=True, type=uuid.UUID, help="organization uuid")
    ap.add_argument("--repo", type=uuid.UUID, help="restrict to one repository uuid")
    ap.add_argument("--set", dest="set_name", default=DEFAULT_SET)
    ap.add_argument("--split", choices=("tune", "heldout", "all"), default="all")
    ap.add_argument("--ks", default="1,3,5,10", help="comma separated k values for recall@k")
    ap.add_argument("--k", type=int, default=5)
    ap.add_argument("--code-sha", help="code version stamp (default: env WARDEN_GIT_SHA)")
    ap.add_argument("--json", action="store_true", help="emit JSON instead of a table")
    ap.add_argument("--compare", choices=("previous",), help="diff against the previous run")
    ap.add_argument("--allow-fake", action="store_true", help="allow the fake embedder (tests)")
    args = ap.parse_args(argv)
    try:
        ks = tuple(int(x) for x in args.ks.split(",") if x.strip())
    except ValueError:
        print("error: --ks must be comma separated integers", file=sys.stderr)
        return 2

    from app.db import SessionLocal

    with SessionLocal() as db:
        try:
            out = run_eval(
                db, args.org, set_name=args.set_name, repo_id=args.repo, split=args.split, ks=ks,
                k=args.k, code_sha=args.code_sha, allow_fake=args.allow_fake,
            )
        except RunnerError as e:
            print(f"error: {e}", file=sys.stderr)
            return 2
        except RunFailed as e:
            print(f"error: run failed: {e}", file=sys.stderr)
            return 1
        cmp_out = compare(db, args.org, out["run_id"]) if args.compare else None
    if args.json:
        payload = {"run_id": str(out["run_id"]), "status": out["status"],
                   "config": out["config"], **out["report"]}
        if args.compare:
            payload["compare"] = cmp_out
        print(json.dumps(payload, indent=2))
    else:
        print(f"run {out['run_id']}")
        print(retrieval.format_report(out["report"]))
        if args.compare:
            print(format_compare(cmp_out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
