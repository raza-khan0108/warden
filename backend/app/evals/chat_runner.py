"""Chat eval runner: answers, citations and refusals for an eval set of kind 'chat'.

    python -m app.evals.chat_runner --org <uuid> [--repo <uuid>] [--set chat-core]
        [--split tune|heldout|all] [--limit N] [--sleep SECONDS] [--resume RUN_ID] [--dry-run]
        [--code-sha <sha>] [--json] [--compare previous] [--allow-fake]

Load the set first (see app/evals/loader.py):

    python -m app.evals.loader --org <uuid> --kind chat --set chat-core \\
        --cases app/evals/chat_cases.jsonl

Each case goes through the same building blocks as the chat endpoint (hybrid_search with
chat_top_k and DEFAULT_SOURCE_TYPES, is_weak with chat_max_distance, build_messages_within,
router.stream with SYSTEM_PROMPT, extract_citations, the same privacy gate) but NOT through
chat.prepare / stream_answer: no conversations or messages are written, so eval questions never
show up in users' chat history, and there is no answer cache, so every run measures the model.
Token usage is recorded (llm_store.add_usage) and the org daily budget is honoured.

Lifecycle: the eval_runs row is committed 'running' before any LLM call; every case's eval_results
row is committed right after the case, so a crash or rate limit loses nothing. A crash marks the
run 'failed' (redacted error). `--resume RUN_ID` continues a failed (or idle running) run of the
same org and set, skipping cases that already have a result, and keeps the original stamp (it
refuses if the indexed sha, embedder, prompt version or search params changed). Hitting the daily
token budget fails the run with error "token_budget_exceeded"; resume after it resets.

faithfulness_score is left NULL (the judge is a later step). Never stores or prints chunk text
or prompts; answer_excerpt is the redacted model answer (org-scoped, like chat messages).
Exit codes: 0 ok, 2 bad input or config, 1 run failed.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import re
import sys
import time
import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, select

from app.agents.llm_gate import budget_error
from app.config import get_settings
from app.evals import retrieval
from app.evals.loader import DEFAULT_CHAT_SET, load_cases_from_db
from app.evals.runner import (
    RunFailed,
    RunnerError,
    _embedder_fields,
    _indexed_shas,
    _redact_err,
    _scoped_set,
    build_stamp,
    previous_run,
)
from app.mcp.redact import redact_text
from app.models import EvalCase, EvalResult, EvalRun, Repository
from app.services import llm_store
from app.services import search as search_mod
from app.services.chat import (
    DEFAULT_SOURCE_TYPES,
    MAX_ANSWER_TOKENS,
    PROMPT_VERSION,
    SYSTEM_PROMPT,
    _as_router,
    build_messages_within,
    document_urls,
    extract_citations,
    is_weak,
)
from app.services.llm import REFUSAL, LLMError, TextDelta, Usage, estimate_tokens, get_llm
from app.services.llm_router import UNBOUNDED_BUDGET, Routed, spec_of
from app.services.search import EmbeddingMismatchError, SearchError, hybrid_search

log = logging.getLogger(__name__)

SPLITS = ("tune", "heldout")
ANSWER_EXCERPT_CHARS = 4000
IDLE_SECONDS = 900  # a 'running' run with no activity for this long may be resumed
BUDGET_ERROR = "token_budget_exceeded"


def _stops_run(e: LLMError) -> bool:
    """LLM failures that make every later case fail too (nothing eligible / bad credentials):
    stop instead of recording N errors. A retryable no_provider means providers are only cooling
    down or rate limited right now, which is a per-case error."""
    return (e.kind == "no_provider" and not e.retryable) or e.kind == "auth"

# ---- refusal detection ------------------------------------------------------------------------

_NOT_ENOUGH_PREFIXES = (
    "i couldn't find", "i could not find", "i can't find", "i cannot find",
    "i was unable to find", "i wasn't able to find", "i don't have enough", "i do not have enough",
    "there is not enough", "there isn't enough", "there is insufficient", "not enough information",
    "insufficient information", "the sources are insufficient", "the sources are not sufficient",
    "the sources do not", "the sources don't", "the sources provided do not",
    "the provided sources are insufficient", "the provided sources do not",
    "the provided sources don't", "the supplied sources do not", "sources are insufficient",
    "the supplied sources are insufficient", "the supplied sources don't",
    "the provided sources are not", "the provided sources contain no",
    "the sources contain no", "the sources contain nothing", "no relevant information",
    "the indexed code does not", "the indexed code doesn't",
)


# A leading apology ("I'm sorry, but ...", "Unfortunately, ...") must not hide a refusal.
_APOLOGY_RE = re.compile(
    r"^(?:(?:i'm|i am|we're|we are) (?:sorry|afraid)|sorry|apologies|unfortunately|"
    r"regrettably|sadly)[,.:;]?\s*(?:but\s*)?(?:,\s*)?(?:that\s*)?",
    re.IGNORECASE,
)


def is_refusal(answer: str, valid_citations: int = 0) -> bool:
    """True when the answer declines to answer: exactly chat.REFUSAL, or it starts with a
    not-enough-information phrase (the system prompt's "sources are insufficient" style) and
    cites no valid source. An answer with valid citations is never a refusal unless it is the
    exact REFUSAL text."""
    norm = " ".join(answer.replace("’", "'").split())
    if not norm:
        return False
    if norm == REFUSAL:
        return True
    if valid_citations > 0:
        return False
    return _APOLOGY_RE.sub("", norm, count=1).lower().startswith(_NOT_ENOUGH_PREFIXES)


# ---- stamp ------------------------------------------------------------------------------------


def chat_stamp_fields(router, top_k: int, max_distance: float) -> dict[str, Any]:
    """The chat-specific part of the stamp (goes to config['chat'])."""
    return {
        "providers": [f"{spec_of(p).name}:{spec_of(p).model}" for p in router.providers],
        "prompt_version": PROMPT_VERSION,
        "max_answer_tokens": MAX_ANSWER_TOKENS,
        "top_k": top_k,
        "max_distance": max_distance,
        "source_types": list(DEFAULT_SOURCE_TYPES),
    }


# ---- scoring (pure) ---------------------------------------------------------------------------


def _rate(num: int, den: int) -> float | None:
    return num / den if den else None


def summarize_chat(
    rows: list[dict[str, Any]], *, k: int, split: str, partial: bool = False,
    per_split: bool = True,
) -> dict[str, Any]:
    """rows: {id, split, error, hit, rank, chat: judge['chat']}. Rates are over cases that
    completed without error; `errors` is reported separately."""
    ok = [r for r in rows if not r.get("error")]
    c = [r["chat"] for r in ok]
    in_rows = [r for r in ok if not r["chat"].get("expect_refusal")]
    off_rows = [r for r in ok if r["chat"].get("expect_refusal")]
    answered_in = [r for r in in_rows if not r["chat"].get("refused")]
    valid = sum(r["chat"].get("citations_valid", 0) for r in answered_in)
    dropped = sum(r["chat"].get("citations_dropped", 0) for r in answered_in)
    out: dict[str, Any] = {
        "n": len(rows),
        "answered": sum(1 for x in c if not x.get("refused")),
        "refused": sum(1 for x in c if x.get("refused")),
        "errors": len(rows) - len(ok),
        "in_scope": {
            "n": len(in_rows),
            "refused": sum(1 for r in in_rows if r["chat"].get("refused")),
            "cited_expected_rate": _rate(
                sum(1 for r in in_rows if r["chat"].get("cited_expected")), len(in_rows)),
            "retrieval_hit_rate": _rate(sum(1 for r in in_rows if r.get("hit")), len(in_rows)),
            "citation_valid_rate": _rate(valid, valid + dropped),
        },
        "off_topic": {
            "n": len(off_rows),
            "refusal_rate": _rate(
                sum(1 for r in off_rows if r["chat"].get("refused")), len(off_rows)),
        },
        "refusal_correct_rate": _rate(sum(1 for x in c if x.get("refusal_correct")), len(ok)),
        "tokens": {
            "input": sum(int(x.get("in_tokens") or 0) for x in c),
            "output": sum(int(x.get("out_tokens") or 0) for x in c),
        },
        "k": k,
        "split": split,
        "partial": partial,
    }
    if per_split:
        out["per_split"] = {
            s: {
                key: v
                for key, v in summarize_chat(
                    [r for r in rows if r["split"] == s], k=k, split=s, partial=partial,
                    per_split=False,
                ).items()
                if key not in ("k", "split", "partial")
            }
            for s in SPLITS
            if any(r["split"] == s for r in rows)
        }
    return out


def _stored_rows(db, org_id: uuid.UUID, run_id: uuid.UUID) -> list[dict[str, Any]]:
    q = (
        select(EvalCase.slug, EvalCase.split, EvalResult.retrieval_hit, EvalResult.rank,
               EvalResult.error, EvalResult.judge)
        .join(EvalResult, (EvalResult.eval_case_id == EvalCase.id)
              & (EvalResult.org_id == EvalCase.org_id))
        .where(EvalResult.org_id == org_id, EvalResult.eval_run_id == run_id,
               EvalCase.org_id == org_id)
        .order_by(EvalCase.created_at, EvalCase.slug)
    )
    return [
        {"id": s, "split": sp, "hit": h, "rank": rk, "error": e, "chat": (j or {}).get("chat", {})}
        for s, sp, h, rk, e, j in db.execute(q)
    ]


# ---- one case ---------------------------------------------------------------------------------


def _is_private(db, org_id: uuid.UUID, hits) -> bool:
    """Identical to chat.make_plan: any repo private, or not found in the org (missing)."""
    repo_ids = {h.repository_id for h in hits}
    privacy = llm_store.repo_privacy(db, org_id, repo_ids)
    return any(privacy.get(rid, True) for rid in repo_ids)


def _retrieve(db, org_id, case, *, repo_id, embedder, top_k, max_distance) -> dict[str, Any]:
    hits = hybrid_search(
        db, org_id, case["question"], k=top_k, repository_id=repo_id,
        source_types=DEFAULT_SOURCE_TYPES, embedder=embedder,
    )
    urls = document_urls(db, org_id, hits)
    weak = is_weak(hits, max_distance, vector_meaningful=not embedder.name.startswith("fake"))
    rank = None if case.get("expect_refusal") else retrieval.first_hit_rank(case, hits)
    return {"hits": hits, "urls": urls, "weak": weak, "rank": rank}


def _chat_judge(**kw: Any) -> dict[str, Any]:
    base = {
        "weak": False, "refused": False, "provider": "", "model": "", "in_tokens": 0,
        "out_tokens": 0, "citations_valid": 0, "citations_dropped": 0, "cited_expected": None,
        "expect_refusal": False, "refusal_correct": None,
    }
    base.update(kw)
    return {"chat": base}


class BudgetExceeded(Exception):
    pass


def _answer_case(db, org_id, case, ret, router, allow_fake) -> dict[str, Any]:
    """Run one case. Returns the eval_results column values (without ids). Raises
    BudgetExceeded / LLMError / other exceptions for the caller to classify."""
    expect_refusal = bool(case.get("expect_refusal"))
    rank = ret["rank"]
    hits = ret["hits"]
    common = {"retrieval_hit": None if expect_refusal else rank is not None, "rank": rank}
    if ret["weak"]:  # same as chat: no LLM call, the canned refusal
        return {
            **common, "answer_excerpt": REFUSAL, "error": None, "llm_called": False,
            "judge": _chat_judge(
                weak=True, refused=True, expect_refusal=expect_refusal,
                refusal_correct=expect_refusal,
            ),
        }
    private = _is_private(db, org_id, hits)
    eligible = router.eligible(private)
    if not eligible:
        raise LLMError("no LLM provider is eligible for this repository's privacy level",
                       "no_provider")
    if not allow_fake and all(spec_of(p).name == "fake" for p in eligible):
        raise LLMError("only the fake provider is eligible", "no_provider")
    if budget_error(db, org_id):
        raise BudgetExceeded()
    db.commit()  # release the read transaction before a slow LLM call

    def builder(budget: int):
        return build_messages_within([], case["question"], hits, budget)

    parts: list[str] = []
    usage: Usage | None = None
    provider = model = ""
    hits_used = hits
    sent_est = 0
    for ev in router.stream(SYSTEM_PROMPT, None, MAX_ANSWER_TOKENS, private=private,
                            builder=builder):
        if isinstance(ev, Routed):
            hits_used, provider, model = ev.hits_used, ev.provider, ev.model
            sent_est = ev.input_tokens_est
            parts.clear()
        elif isinstance(ev, TextDelta):
            parts.append(ev.text)
        elif isinstance(ev, Usage):
            usage = ev
    answer = "".join(parts)
    valid, dropped = extract_citations(answer, hits_used, ret["urls"])
    in_tok = usage.input_tokens if usage else sent_est
    out_tok = usage.output_tokens if usage else estimate_tokens(answer)
    try:
        llm_store.add_usage(db, org_id, in_tok, out_tok)
    except Exception as e:  # noqa: BLE001 - accounting must not lose the answer
        db.rollback()
        log.warning("eval usage write failed: %s", type(e).__name__)
    refused = is_refusal(answer, len(valid))
    cited_expected: bool | None = None
    if not expect_refusal:
        ids = {c["chunk_id"] for c in valid}
        cited_expected = any(
            retrieval.matches(case, h) for h in hits_used if str(h.chunk_id) in ids
        )
    return {
        **common, "answer_excerpt": redact_text(answer)[:ANSWER_EXCERPT_CHARS], "error": None,
        "llm_called": True,
        "judge": _chat_judge(
            weak=False, refused=refused, provider=provider, model=model, in_tokens=in_tok,
            out_tokens=out_tok, citations_valid=len(valid), citations_dropped=dropped,
            cited_expected=cited_expected, expect_refusal=expect_refusal,
            refusal_correct=refused == expect_refusal,
        ),
    }


# ---- preflight --------------------------------------------------------------------------------


def _resolve_embedder(embedder, allow_fake: bool):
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
    return embedder


def _check_repo(db, org_id, repo_id) -> None:
    if repo_id is not None and db.scalar(
        select(Repository.id).where(Repository.id == repo_id, Repository.org_id == org_id)
    ) is None:
        raise RunnerError(f"repository not found in this organization: {repo_id}")


def _select_cases(db, org_id, set_name, split, limit) -> list[dict[str, Any]]:
    if split not in (*SPLITS, "all"):
        raise RunnerError(f"unknown split {split!r}")
    if limit is not None and limit < 1:
        raise RunnerError("--limit must be >= 1")
    cases = retrieval.select_split(load_cases_from_db(db, org_id, set_name), split)
    if limit is not None:
        cases = cases[:limit]
    if not cases:
        raise RunnerError(f"no cases to run in set {set_name!r} for split {split!r}")
    return cases


def _preflight_llm(db, org_id, cases, router, allow_fake, *, repo_id, embedder, top_k,
                   max_distance) -> None:
    """Exit-2 conditions detectable before the run row exists. The first case that needs an LLM
    decides eligibility from its privacy."""
    if not allow_fake and all(spec_of(p).name == "fake" for p in router.providers):
        raise RunnerError(
            "the LLM chain is fake-only: answers would be meaningless "
            "(pass --allow-fake to run anyway)"
        )
    for c in cases:
        try:
            ret = _retrieve(db, org_id, c, repo_id=repo_id, embedder=embedder, top_k=top_k,
                            max_distance=max_distance)
        except EmbeddingMismatchError as e:
            raise RunnerError(e.detail) from None
        except SearchError:
            db.rollback()
            continue
        if ret["weak"]:
            continue
        private = _is_private(db, org_id, ret["hits"])
        eligible = router.eligible(private)
        db.commit()
        if not eligible:
            raise RunnerError(
                "no LLM provider is eligible for "
                + ("a private repository (only local or paid_no_training providers may see "
                   "private code)" if private else "this request")
                + "; configure LLM_CHAIN"
            )
        if not allow_fake and all(spec_of(p).name == "fake" for p in eligible):
            raise RunnerError(
                "only the fake provider is eligible for this repository's privacy level "
                "(pass --allow-fake to run anyway)"
            )
        return
    db.commit()


def _validate_resume(db, org_id, prior: EvalRun, config, idle_seconds) -> set[uuid.UUID]:
    if prior.status == "completed":
        raise RunnerError("run is already completed; nothing to resume")
    if prior.status == "running":
        last = db.scalar(select(func.max(EvalResult.created_at)).where(
            EvalResult.org_id == org_id, EvalResult.eval_run_id == prior.id))
        idle = (datetime.now(UTC) - (last or prior.started_at)).total_seconds()
        if idle < idle_seconds:
            raise RunnerError(
                "run is still 'running' with recent activity; resume only a failed or idle run")
    old = prior.config or {}
    oc, nc = old.get("chat") or {}, config["chat"]
    differs = [
        name for name, a, b in (
            ("indexed sha", old.get("indexed_sha"), config["indexed_sha"]),
            ("embedder", old.get("embedder"), config["embedder"]),
            ("chat prompt version", (old.get("prompts") or {}).get("chat"),
             config["prompts"]["chat"]),
            ("search params", old.get("search"), config["search"]),
            ("top_k", oc.get("top_k"), nc["top_k"]),
            ("max_distance", oc.get("max_distance"), nc["max_distance"]),
        ) if a != b
    ]
    if differs:
        raise RunnerError(
            "cannot resume: " + ", ".join(differs) + " changed since the run started; "
            "a mixed run would not be comparable. Start a new run instead."
        )
    return set(db.scalars(select(EvalResult.eval_case_id).where(
        EvalResult.org_id == org_id, EvalResult.eval_run_id == prior.id)))


# ---- run --------------------------------------------------------------------------------------


def _fail(db, org_id, run_id, message: str, *, k, split) -> None:
    db.rollback()
    try:
        row = db.get(EvalRun, run_id)
        if row is not None and row.org_id == org_id:
            rows = _stored_rows(db, org_id, run_id)
            row.status = "failed"
            row.finished_at = datetime.now(UTC)
            row.summary = {**summarize_chat(rows, k=k, split=split, partial=True),
                           "error": message}
            db.commit()
    except Exception:  # pragma: no cover - best effort; keep the original failure
        db.rollback()


def run_chat_eval(
    db,
    org_id: uuid.UUID,
    *,
    set_name: str = DEFAULT_CHAT_SET,
    repo_id: uuid.UUID | None = None,
    split: str | None = None,
    limit: int | None = None,
    sleep: float = 0.0,
    resume: uuid.UUID | None = None,
    dry_run: bool = False,
    code_sha: str | None = None,
    embedder=None,
    router=None,
    allow_fake: bool = False,
    idle_seconds: int = IDLE_SECONDS,
    sleep_fn=time.sleep,
) -> dict[str, Any]:
    es = _scoped_set(db, org_id, set_name, kind="chat")
    _check_repo(db, org_id, repo_id)
    settings = get_settings()
    top_k, max_distance = settings.chat_top_k, settings.chat_max_distance
    if sleep < 0:
        raise RunnerError("--sleep must be >= 0")
    router = router or _as_router(get_llm())
    embedder = _resolve_embedder(embedder, allow_fake)

    prior: EvalRun | None = None
    if resume is not None:
        if dry_run:
            raise RunnerError("--dry-run cannot be combined with --resume")
        prior = db.scalar(select(EvalRun).where(EvalRun.id == resume, EvalRun.org_id == org_id,
                                                EvalRun.eval_set_id == es.id))
        if prior is None:
            raise RunnerError(f"run not found for this organization and set: {resume}")
        pc = prior.config or {}
        if split not in (None, pc.get("split")):
            raise RunnerError(
                f"--split {split!r} differs from the run being resumed ({pc.get('split')!r})")
        split = pc.get("split") or "all"
        if pc.get("repository_id") != (str(repo_id) if repo_id else None):
            raise RunnerError("--repo differs from the run being resumed")
        limit = pc.get("limit")
    split = split or "all"
    cases = _select_cases(db, org_id, set_name, split, limit)

    if dry_run:
        return _dry_run(db, org_id, cases, router, repo_id=repo_id, embedder=embedder,
                        top_k=top_k, max_distance=max_distance)

    from app.agents.pr_review import PROMPT_VERSION as PR_PROMPT

    ename, emodel, edim = _embedder_fields(embedder)
    config, agent_version = build_stamp(
        code_sha=code_sha or os.environ.get("WARDEN_GIT_SHA"),
        indexed_shas=_indexed_shas(db, org_id, repo_id),
        embedder_name=ename, embedder_model=emodel, embedder_dim=edim,
        rrf_k=search_mod.RRF_K, vec_weight=search_mod.VEC_WEIGHT,
        fts_weight=search_mod.FTS_WEIGHT, rerank=bool(settings.rerank_enabled),
        chat_prompt_version=PROMPT_VERSION, pr_review_prompt_version=PR_PROMPT,
        set_name=set_name, split=split, ks=(), k=top_k, n_cases=len(cases),
        chat=chat_stamp_fields(router, top_k, max_distance),
    )
    config["limit"] = limit
    config["repository_id"] = str(repo_id) if repo_id else None

    done: set[uuid.UUID] = set()
    if prior is not None:
        done = _validate_resume(db, org_id, prior, config, idle_seconds)
    _preflight_llm(db, org_id, cases, router, allow_fake, repo_id=repo_id, embedder=embedder,
                   top_k=top_k, max_distance=max_distance)

    case_ids = {
        r.slug: r.id
        for r in db.scalars(
            select(EvalCase).where(EvalCase.org_id == org_id, EvalCase.eval_set_id == es.id)
        )
    }
    if prior is not None:
        run_id = prior.id
        prior.status = "running"
        prior.finished_at = None
        db.commit()
    else:
        run = EvalRun(org_id=org_id, eval_set_id=es.id, agent_version=agent_version,
                      status="running", config=config, summary={})
        db.add(run)
        db.commit()  # visible as 'running' before any LLM call
        run_id = run.id

    todo = [c for c in cases if case_ids[c["id"]] not in done]
    try:
        for i, c in enumerate(todo):
            try:
                ret = _retrieve(db, org_id, c, repo_id=repo_id, embedder=embedder, top_k=top_k,
                                max_distance=max_distance)
                res = _answer_case(db, org_id, c, ret, router, allow_fake)
            except (SearchError, LLMError) as e:
                if isinstance(e, EmbeddingMismatchError) or (
                    isinstance(e, LLMError) and _stops_run(e)
                ):
                    raise
                db.rollback()
                res = {
                    "retrieval_hit": None, "rank": None, "answer_excerpt": None,
                    "error": _redact_err(e), "llm_called": False,
                    "judge": _chat_judge(expect_refusal=bool(c.get("expect_refusal"))),
                }
            llm_called = res.pop("llm_called")
            db.add(EvalResult(org_id=org_id, eval_run_id=run_id, eval_case_id=case_ids[c["id"]],
                              faithfulness_score=None, **res))
            db.commit()  # each finished case survives a later crash or rate limit
            if sleep and llm_called and i < len(todo) - 1:
                sleep_fn(sleep)
        rows = _stored_rows(db, org_id, run_id)
        summary = summarize_chat(rows, k=top_k, split=split)
        row = db.get(EvalRun, run_id)
        row.status = "completed"
        row.finished_at = datetime.now(UTC)
        row.summary = summary
        db.commit()
    except BaseException as e:
        msg = BUDGET_ERROR if isinstance(e, BudgetExceeded) else _redact_err(e)
        _fail(db, org_id, run_id, msg, k=top_k, split=split)
        if isinstance(e, (KeyboardInterrupt, SystemExit)):
            raise
        if isinstance(e, EmbeddingMismatchError):
            raise RunnerError(e.detail) from None
        raise RunFailed(msg, run_id) from None

    return {"run_id": run_id, "status": "completed", "summary": summary, "rows": rows,
            "config": config if prior is None else row.config}


def _dry_run(db, org_id, cases, router, *, repo_id, embedder, top_k, max_distance):
    per_case = []
    privacies: set[bool] = set()
    est_total = 0
    for c in cases:
        try:
            ret = _retrieve(db, org_id, c, repo_id=repo_id, embedder=embedder, top_k=top_k,
                            max_distance=max_distance)
        except EmbeddingMismatchError as e:
            raise RunnerError(e.detail) from None
        except SearchError:
            db.rollback()
            per_case.append({"id": c["id"], "split": c.get("split", "tune"), "status": "error",
                             "rank": None, "est_tokens": 0})
            continue
        est = 0
        if not ret["weak"]:
            privacies.add(_is_private(db, org_id, ret["hits"]))
            msgs, _ = build_messages_within([], c["question"], ret["hits"], UNBOUNDED_BUDGET)
            est = estimate_tokens(SYSTEM_PROMPT) + sum(
                estimate_tokens(m["content"]) for m in msgs) + MAX_ANSWER_TOKENS
        est_total += est
        per_case.append({
            "id": c["id"], "split": c.get("split", "tune"),
            "status": "weak" if ret["weak"] else "hit" if ret["rank"] else "retrieved",
            "retrieval_hit": None if c.get("expect_refusal") else ret["rank"] is not None,
            "rank": ret["rank"], "est_tokens": est,
        })
    db.commit()
    eligible = {
        ("private" if p else "public"): [
            f"{spec_of(x).name}:{spec_of(x).model}" for x in router.eligible(p)]
        for p in sorted(privacies)
    }
    return {
        "dry_run": True, "n": len(cases), "cases": per_case, "eligible": eligible,
        "llm_cases": sum(1 for r in per_case if r["est_tokens"]), "est_tokens": est_total,
    }


# ---- compare ----------------------------------------------------------------------------------

_METRICS = (
    ("cited_expected_rate", ("in_scope", "cited_expected_rate")),
    ("retrieval_hit_rate", ("in_scope", "retrieval_hit_rate")),
    ("citation_valid_rate", ("in_scope", "citation_valid_rate")),
    ("refusal_rate", ("off_topic", "refusal_rate")),
    ("refusal_correct_rate", ("refusal_correct_rate",)),
)


def _dig(d: Any, path: tuple[str, ...]):
    for p in path:
        d = d.get(p) if isinstance(d, dict) else None
    return d


def compare_chat(db, org_id: uuid.UUID, run_id: uuid.UUID) -> dict[str, Any] | None:
    cur = db.scalar(select(EvalRun).where(EvalRun.id == run_id, EvalRun.org_id == org_id))
    prev = previous_run(db, org_id, run_id)
    if cur is None or prev is None:
        return None
    cs, ps = cur.summary or {}, prev.summary or {}
    deltas = {}
    for name, path in _METRICS:
        a, b = _dig(cs, path), _dig(ps, path)
        if a is not None and b is not None:
            deltas[name] = a - b
    now = {r["id"]: r for r in _stored_rows(db, org_id, cur.id)}
    before = {r["id"]: r for r in _stored_rows(db, org_id, prev.id)}
    flipped: dict[str, dict[str, list[str]]] = {}
    for metric in ("cited_expected", "refusal_correct"):
        gained, lost = [], []
        for slug in sorted(set(now) & set(before)):
            if now[slug]["error"] or before[slug]["error"]:
                continue
            a, b = now[slug]["chat"].get(metric), before[slug]["chat"].get(metric)
            if a is None or b is None:
                continue
            if a and not b:
                gained.append(slug)
            elif b and not a:
                lost.append(slug)
        flipped[metric] = {"gained": gained, "lost": lost}
    cc, pc = cur.config or {}, prev.config or {}
    cch, pch = cc.get("chat") or {}, pc.get("chat") or {}
    differs = [
        name for name, a, b in (
            ("indexed_sha", cc.get("indexed_sha"), pc.get("indexed_sha")),
            ("embedder", cc.get("embedder"), pc.get("embedder")),
            ("provider chain", cch.get("providers"), pch.get("providers")),
            ("prompt version", cch.get("prompt_version"), pch.get("prompt_version")),
            ("search params",
             (cc.get("search"), cch.get("top_k"), cch.get("max_distance")),
             (pc.get("search"), pch.get("top_k"), pch.get("max_distance"))),
        ) if a != b
    ]
    return {
        "previous_run_id": str(prev.id), "previous_agent_version": prev.agent_version,
        "deltas": deltas, "flipped": flipped, "stamp_differs": differs,
        "comparable": not differs,
    }


def format_compare(c: dict[str, Any] | None) -> str:
    if c is None:
        return "compare: no previous completed run of this set/split to compare against"
    lines = [f"compare vs previous run {c['previous_run_id']} ({c['previous_agent_version']})"]
    for name, d in c["deltas"].items():
        lines.append(f"  {name:<22} {d * 100:+.1f} pts")
    any_flip = False
    for metric, f in c["flipped"].items():
        if f["gained"]:
            any_flip = True
            lines.append(f"  {metric} now true: " + ", ".join(f["gained"]))
        if f["lost"]:
            any_flip = True
            lines.append(f"  {metric} now false: " + ", ".join(f["lost"]))
    if not any_flip:
        lines.append("  no case flipped")
    if c["stamp_differs"]:
        lines.append("WARNING: stamps differ in " + ", ".join(c["stamp_differs"])
                     + "; scores are not directly comparable")
    return "\n".join(lines)


# ---- output -----------------------------------------------------------------------------------


def _pct(x: float | None) -> str:
    return "n/a" if x is None else f"{x * 100:.1f}%"


def _yn(x: bool | None) -> str:
    return "-" if x is None else "yes" if x else "no"


def format_report(summary: dict[str, Any], rows: list[dict[str, Any]]) -> str:
    w = max([len(r["id"]) for r in rows] + [2])
    lines = [f"{'id':<{w}}  outcome   rank  cited  correct"]
    for r in rows:
        ch = r["chat"]
        outcome = "ERROR" if r["error"] else "refused" if ch.get("refused") else "answered"
        lines.append(
            f"{r['id']:<{w}}  {outcome:<8}  {r['rank'] or '-':<4}  "
            f"{_yn(ch.get('cited_expected')):<5}  {_yn(ch.get('refusal_correct'))}"
        )
    s, i, o = summary, summary["in_scope"], summary["off_topic"]
    lines += [
        f"cases {s['n']}: answered {s['answered']}, refused {s['refused']}, errors {s['errors']}",
        f"in-scope ({i['n']}): cited expected {_pct(i['cited_expected_rate'])}, "
        f"retrieval hit {_pct(i['retrieval_hit_rate'])}, "
        f"valid citations {_pct(i['citation_valid_rate'])}, refused {i['refused']}",
        f"off-topic ({o['n']}): refusal rate {_pct(o['refusal_rate'])}",
        f"refusal correct: {_pct(s['refusal_correct_rate'])}",
        f"tokens: in {s['tokens']['input']}, out {s['tokens']['output']}",
    ]
    if s.get("partial"):
        lines.append("PARTIAL run")
    return "\n".join(lines)


def format_dry_run(d: dict[str, Any]) -> str:
    w = max([len(r["id"]) for r in d["cases"]] + [2])
    lines = [f"dry run: {d['n']} cases, no LLM call, no run row",
             f"{'id':<{w}}  retrieval  est tokens"]
    for r in d["cases"]:
        lines.append(f"{r['id']:<{w}}  {r['status']:<9}  {r['est_tokens']}")
    for level, names in d["eligible"].items():
        lines.append(f"eligible providers ({level} repos): " + (", ".join(names) or "NONE"))
    lines.append(f"LLM calls: {d['llm_cases']}; rough token estimate: {d['est_tokens']}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m app.evals.chat_runner", description=__doc__)
    ap.add_argument("--org", required=True, type=uuid.UUID, help="organization uuid")
    ap.add_argument("--repo", type=uuid.UUID, help="restrict to one repository uuid")
    ap.add_argument("--set", dest="set_name", default=DEFAULT_CHAT_SET)
    ap.add_argument("--split", choices=("tune", "heldout", "all"), default=None)
    ap.add_argument("--limit", type=int, help="score only the first N cases")
    ap.add_argument("--sleep", type=float, default=0.0, help="seconds between LLM cases")
    ap.add_argument("--resume", type=uuid.UUID, help="continue this failed/idle run")
    ap.add_argument("--dry-run", action="store_true", help="no LLM call, no run row")
    ap.add_argument("--code-sha", help="code version stamp (default: env WARDEN_GIT_SHA)")
    ap.add_argument("--json", action="store_true", help="emit JSON instead of a table")
    ap.add_argument("--compare", choices=("previous",), help="diff against the previous run")
    ap.add_argument("--allow-fake", action="store_true", help="allow fake embedder/LLM (tests)")
    args = ap.parse_args(argv)

    from app.db import SessionLocal

    with SessionLocal() as db:
        try:
            out = run_chat_eval(
                db, args.org, set_name=args.set_name, repo_id=args.repo, split=args.split,
                limit=args.limit, sleep=args.sleep, resume=args.resume, dry_run=args.dry_run,
                code_sha=args.code_sha, allow_fake=args.allow_fake,
            )
        except RunnerError as e:
            print(f"error: {e}", file=sys.stderr)
            return 2
        except RunFailed as e:
            print(f"error: run failed: {e}"
                  + (f" (resume with --resume {e.run_id})" if e.run_id else ""), file=sys.stderr)
            return 1
        if out.get("dry_run"):
            print(json.dumps(out, indent=2) if args.json else format_dry_run(out))
            return 0
        cmp_out = compare_chat(db, args.org, out["run_id"]) if args.compare else None
    if args.json:
        payload = {"run_id": str(out["run_id"]), "status": out["status"],
                   "config": out["config"], **out["summary"], "results": out["rows"]}
        if args.compare:
            payload["compare"] = cmp_out
        print(json.dumps(payload, indent=2))
    else:
        print(f"run {out['run_id']}")
        print(format_report(out["summary"], out["rows"]))
        if args.compare:
            print(format_compare(cmp_out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
