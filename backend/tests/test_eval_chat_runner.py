"""Chat eval runner: scoring, refusals, citations, privacy, budget/resume, isolation, loader."""
import json
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import func, select, text

from app.config import get_settings
from app.db import SessionLocal
from app.evals import build_chat_cases, chat_runner, loader, retrieval
from app.evals.chat_runner import is_refusal, run_chat_eval
from app.evals.loader import LoaderError, load_cases_from_db, load_file
from app.evals.retrieval import CasesError, load_cases
from app.evals.runner import RunFailed, RunnerError, build_stamp
from app.models import (
    Chunk,
    Conversation,
    Document,
    EvalCase,
    EvalResult,
    EvalRun,
    EvalSet,
    LLMCache,
    Message,
)
from app.services import llm_store
from app.services.embeddings import FakeEmbedder
from app.services.llm import REFUSAL, FakeLLM, LLMError, ProviderSpec, TextDelta, Usage
from app.services.llm_limits import LimitManager
from app.services.llm_router import LLMRouter

EMB = FakeEmbedder()
SHA = "a" * 40
CITE_A = "[a.py@aaaaaaa:1-5]"
USAGE = (100, 20)
PRIVATE_BODY = "UNIQUE_CHUNK_BODY_MARKER def secret_code(): pass"
SECRET = "ghp_abcdefghijklmnopqrstuvwxyz0123456789"

# (slug, question, path, expect_refusal, split)
CASES = [
    ("c1-alpha", "alpha widget handler", "a.py", False, "tune"),
    ("c2-beta", "beta gadget parser", "b.py", False, "tune"),
    ("c3-weak", "qqqq wwww eeee rrrr", "c.py", False, "heldout"),
    ("c4-off-weak", "zzzz yyyy xxxx vvvv", None, True, "heldout"),
    ("c5-off-answered", "alpha widget poem", None, True, "heldout"),
]


class Scripted:
    """Provider double: answers by question text. fn(question) -> str | Exception."""

    configured = True

    def __init__(self, fn, policy="local", name="scripted"):
        self.fn = fn
        self.spec = ProviderSpec(name, name + "-model", policy)
        self.questions: list[str] = []

    @property
    def name(self):
        return self.spec.model

    def stream(self, system, messages, max_tokens=1024, json_mode=False):
        q = messages[-1]["content"].rsplit("Question: ", 1)[-1]
        self.questions.append(q)
        out = self.fn(q)
        if isinstance(out, Exception):
            raise out
        yield TextDelta(out)
        yield Usage(*USAGE)


def default_answer(q):
    if q.startswith("alpha widget handler"):
        return f"The handler lives in a.py {CITE_A}."
    if q.startswith("beta gadget"):
        return "It parses gadgets [zzz.py@aaaaaaa:1-5]."  # not a retrieved chunk
    return f"Sure, here is a poem {CITE_A}"


def router_for(p):
    return LLMRouter([p], limits=LimitManager())


def add_chunk(db, org, repo, path, body):
    doc = Document(org_id=org.id, repository_id=repo.id, source_type="code", path=path,
                   content_hash=uuid.uuid4().hex, commit_sha=SHA)
    db.add(doc)
    db.flush()
    db.add(Chunk(org_id=org.id, document_id=doc.id, text=body, start_line=1, end_line=5,
                 embedding=EMB.embed([body])[0], embedding_model=EMB.name))
    db.commit()


def seed_set(db, org, name="chat-core", kind="chat", cases=CASES):
    es = EvalSet(org_id=org.id, name=name, kind=kind)
    db.add(es)
    db.flush()
    for slug, q, path, refusal, split in cases:
        db.add(EvalCase(
            org_id=org.id, eval_set_id=es.id, slug=slug, question=q, split=split,
            expected_chunks=[] if refusal else [{"path": path, "symbol": None,
                                                 "line_range": None}],
            spec={"expect_refusal": True} if refusal else {},
        ))
    db.commit()


def seed_chunks(db, org, repo):
    add_chunk(db, org, repo, "a.py", f"alpha widget handler {PRIVATE_BODY}")
    add_chunk(db, org, repo, "b.py", f"beta gadget parser {PRIVATE_BODY}")
    add_chunk(db, org, repo, "other.py", "something else entirely")


@pytest.fixture
def world(db, make_user, make_org, make_repo):
    org = make_org(make_user("own"))
    repo = make_repo(org)
    repo.is_private = False  # public: a public_only provider may answer
    db.commit()
    seed_chunks(db, org, repo)
    seed_set(db, org)
    return org, repo


def go(db, org, fn=default_answer, **kw):
    kw.setdefault("allow_fake", True)
    kw.setdefault("embedder", EMB)
    prov = kw.pop("provider", None) or Scripted(fn)
    kw.setdefault("router", router_for(prov))
    out = run_chat_eval(db, org.id, **kw)
    out["provider"] = prov
    return out


def results(db, run_id):
    rows = db.execute(
        select(EvalCase.slug, EvalResult)
        .join(EvalResult, EvalResult.eval_case_id == EvalCase.id)
        .where(EvalResult.eval_run_id == run_id)
    ).all()
    return {s: r for s, r in rows}


def count(db, model):
    return db.scalar(select(func.count()).select_from(model))


# ---- is_refusal ---------------------------------------------------------------------------


def test_is_refusal():
    assert is_refusal(REFUSAL)
    assert is_refusal("  " + REFUSAL + "\n")
    assert is_refusal("The sources are insufficient to answer this.")
    assert is_refusal("I couldn’t find anything about that in the sources.")
    assert is_refusal("Not enough information in the provided sources.")
    assert not is_refusal("")
    assert not is_refusal("The handler lives in a.py [a.py@aaaaaaa:1-5].")
    assert not is_refusal("The sources are insufficient [a.py@aaaaaaa:1-5].", 1)
    assert is_refusal(REFUSAL, 3)  # the exact refusal text always counts
    assert not is_refusal("Here is how it works. The sources are insufficient for the rest.")


def test_is_refusal_real_baseline_phrasings():
    # Both were missed in baseline run 3947a4f4 and scored as answered.
    assert is_refusal("The supplied sources are insufficient to answer the question about the "
                      "capital city of Australia and its population.")
    assert is_refusal("I’m sorry, but the provided sources do not contain information about "
                      "the year the Berlin Wall fell.")
    assert is_refusal("Unfortunately, I couldn't find that in the sources.")
    assert is_refusal("Sorry, the sources do not cover this.")


def test_is_refusal_apology_alone_is_not_a_refusal():
    assert not is_refusal("I'm sorry, the handler is defined in a.py.")
    assert not is_refusal("Unfortunately the retry loop is in worker.py.")
    assert not is_refusal(
        "I'm sorry, but the provided sources do not contain X [a.py@aaaaaaa:1-5].", 1)


# ---- scoring ------------------------------------------------------------------------------


def test_in_scope_cited_expected_and_stored_fields(db, world):
    org, repo = world
    out = go(db, org, repo_id=repo.id)
    r = results(db, out["run_id"])["c1-alpha"]
    ch = r.judge["chat"]
    assert r.retrieval_hit is True and r.rank == 1 and r.faithfulness_score is None
    assert ch["cited_expected"] is True and ch["citations_valid"] == 1
    assert ch["citations_dropped"] == 0 and ch["refused"] is False
    assert ch["refusal_correct"] is True and ch["expect_refusal"] is False
    assert (ch["provider"], ch["model"]) == ("scripted", "scripted-model")
    assert (ch["in_tokens"], ch["out_tokens"]) == USAGE
    assert r.answer_excerpt == f"The handler lives in a.py {CITE_A}." and r.error is None
    assert set(ch) == {"weak", "refused", "provider", "model", "in_tokens", "out_tokens",
                       "citations_valid", "citations_dropped", "cited_expected", "expect_refusal",
                       "refusal_correct"}


def test_hallucinated_citation_dropped(db, world):
    org, _ = world
    ch = results(db, go(db, org)["run_id"])["c2-beta"].judge["chat"]
    assert ch["citations_valid"] == 0 and ch["citations_dropped"] == 1
    assert ch["cited_expected"] is False and ch["refused"] is False
    assert ch["refusal_correct"] is True


def test_weak_in_scope_refused_without_llm(db, world):
    org, _ = world
    out = go(db, org)
    r = results(db, out["run_id"])["c3-weak"]
    ch = r.judge["chat"]
    assert ch["weak"] and ch["refused"] and ch["refusal_correct"] is False
    assert ch["cited_expected"] is None and r.retrieval_hit is False and r.rank is None
    assert r.answer_excerpt == REFUSAL
    assert not any(q.startswith("qqqq") for q in out["provider"].questions)


def test_off_topic_weak_refusal_correct_no_llm(db, world):
    org, _ = world
    out = go(db, org)
    r = results(db, out["run_id"])["c4-off-weak"]
    ch = r.judge["chat"]
    assert ch["weak"] and ch["refused"] and ch["refusal_correct"] is True
    assert ch["expect_refusal"] is True and r.retrieval_hit is None and r.rank is None
    assert not any(q.startswith("zzzz") for q in out["provider"].questions)


def test_off_topic_wrongly_answered(db, world):
    org, _ = world
    r = results(db, go(db, org)["run_id"])["c5-off-answered"]
    ch = r.judge["chat"]
    assert ch["refused"] is False and ch["refusal_correct"] is False
    assert ch["expect_refusal"] is True and ch["cited_expected"] is None
    assert r.retrieval_hit is None and ch["weak"] is False


def test_model_refusal_counts_as_refused(db, world):
    org, _ = world
    out = go(db, org, fn=lambda q: REFUSAL if q.startswith("alpha widget poem")
             else default_answer(q))
    ch = results(db, out["run_id"])["c5-off-answered"].judge["chat"]
    assert ch["refused"] and ch["refusal_correct"] is True


def test_no_chat_state_written_and_usage_recorded(db, world):
    org, _ = world
    out = go(db, org)
    for model in (Conversation, Message, LLMCache):
        assert count(db, model) == 0
    calls = len(out["provider"].questions)
    assert calls == 3  # c1, c2, c5; the two weak cases never call the model
    assert llm_store.usage_today(db, org.id) == calls * sum(USAGE)
    assert out["summary"]["tokens"] == {"input": calls * USAGE[0], "output": calls * USAGE[1]}
    go(db, org)  # a second run asks the model again: no answer cache
    assert count(db, LLMCache) == 0 and count(db, Message) == 0
    assert llm_store.usage_today(db, org.id) == 2 * calls * sum(USAGE)


def test_summary_matches_independent_recomputation(db, world):
    org, repo = world
    out = go(db, org, repo_id=repo.id)
    run = db.get(EvalRun, out["run_id"])
    rows = db.execute(
        select(EvalCase.slug, EvalCase.split, EvalResult.retrieval_hit, EvalResult.error,
               EvalResult.judge)
        .join(EvalResult, EvalResult.eval_case_id == EvalCase.id)
        .where(EvalResult.eval_run_id == run.id)
    ).all()
    ins = [(h, j["chat"]) for _, _, h, _, j in rows if not j["chat"]["expect_refusal"]]
    offs = [j["chat"] for _, _, _, _, j in rows if j["chat"]["expect_refusal"]]
    s = run.summary
    assert s["n"] == len(rows) == 5 and s["errors"] == 0 and s["partial"] is False
    assert s["answered"] == sum(not j["chat"]["refused"] for *_, j in rows)
    assert s["refused"] == sum(j["chat"]["refused"] for *_, j in rows)
    assert s["in_scope"]["n"] == len(ins) == 3
    assert s["in_scope"]["refused"] == sum(c["refused"] for _, c in ins)
    assert s["in_scope"]["cited_expected_rate"] == sum(bool(c["cited_expected"])
                                                       for _, c in ins) / 3
    assert s["in_scope"]["retrieval_hit_rate"] == sum(bool(h) for h, _ in ins) / 3
    valid = sum(c["citations_valid"] for _, c in ins if not c["refused"])
    dropped = sum(c["citations_dropped"] for _, c in ins if not c["refused"])
    assert s["in_scope"]["citation_valid_rate"] == valid / (valid + dropped) == 0.5
    assert s["off_topic"] == {"n": 2, "refusal_rate": sum(c["refused"] for c in offs) / 2}
    assert s["refusal_correct_rate"] == sum(j["chat"]["refusal_correct"] for *_, j in rows) / 5
    assert s["tokens"]["input"] == sum(j["chat"]["in_tokens"] for *_, j in rows)
    assert s["k"] == get_settings().chat_top_k and s["split"] == "all"
    assert set(s["per_split"]) == {"tune", "heldout"}
    assert s["per_split"]["tune"]["n"] == 2 and s["per_split"]["heldout"]["n"] == 3
    assert out["summary"] == s


def test_retrieval_parity_with_retrieval_runner(db, world):
    org, repo = world
    out = go(db, org, repo_id=repo.id)
    for c in load_cases_from_db(db, org.id, "chat-core"):
        if c.get("expect_refusal"):
            continue
        hits = retrieval.hybrid_search(db, org.id, c["question"], k=get_settings().chat_top_k,
                                       repository_id=repo.id, source_types=("code", "doc"),
                                       embedder=EMB)
        assert results(db, out["run_id"])[c["id"]].rank == retrieval.first_hit_rank(c, hits)


# ---- errors, budget, resume, lifecycle -----------------------------------------------------


def test_rate_limited_case_recorded_and_run_continues(db, world):
    org, _ = world

    def fn(q):
        if q.startswith("beta"):
            return LLMError(f"limit key={SECRET}", "rate_limit", retryable=True, retry_after=0.0)
        return default_answer(q)

    out = go(db, org, fn=fn)
    run = db.get(EvalRun, out["run_id"])
    assert run.status == "completed" and run.summary["errors"] == 1
    r = results(db, run.id)["c2-beta"]
    assert r.error and SECRET not in r.error
    assert r.answer_excerpt is None and r.judge["chat"]["refused"] is False
    s = run.summary
    assert s["n"] == 5 and s["errors"] == 1
    assert s["refused"] == 2 and s["answered"] == 2  # the error is neither
    assert s["in_scope"]["n"] == 2  # c1 and c3; the errored case is excluded from rates
    assert s["refusal_correct_rate"] == 0.5  # c1 and c4 correct of 4 non-error cases
    assert results(db, run.id)["c5-off-answered"].error is None  # run went on after the error


def test_budget_stops_run_and_resume_completes(db, world, monkeypatch):
    org, _ = world
    monkeypatch.setattr(get_settings(), "org_daily_token_budget", 100)
    with pytest.raises(RunFailed) as ei:
        go(db, org)
    run_id = ei.value.run_id
    db.expire_all()
    run = db.get(EvalRun, run_id)
    assert run.status == "failed" and run.finished_at
    assert run.summary["error"] == "token_budget_exceeded" and run.summary["partial"] is True
    assert set(results(db, run_id)) == {"c1-alpha"}  # 120 tokens used >= 100 after the first call
    usage_after = llm_store.usage_today(db, org.id)

    monkeypatch.setattr(get_settings(), "org_daily_token_budget", 0)
    out = go(db, org, resume=run_id)
    assert out["run_id"] == run_id
    db.expire_all()
    run = db.get(EvalRun, run_id)
    assert run.status == "completed" and run.summary["n"] == 5 and not run.summary["partial"]
    assert set(results(db, run_id)) == {c[0] for c in CASES}
    assert len(out["provider"].questions) == 2  # finished cases were not asked again (c2, c5)
    assert llm_store.usage_today(db, org.id) == usage_after + 2 * sum(USAGE)
    assert count(db, EvalRun) == 1


def test_resume_refuses_changed_stamp_and_bad_targets(db, world, monkeypatch):
    org, _ = world
    monkeypatch.setattr(get_settings(), "org_daily_token_budget", 100)
    with pytest.raises(RunFailed) as ei:
        go(db, org)
    run_id = ei.value.run_id
    monkeypatch.setattr(get_settings(), "org_daily_token_budget", 0)

    def patch_cfg(sql, **p):
        db.execute(text(sql), {"r": run_id, **p})
        db.commit()
        db.expire_all()

    patch_cfg("UPDATE eval_runs SET config = jsonb_set(config, '{indexed_sha}', '[\"zzz\"]') "
              "WHERE id = :r")
    with pytest.raises(RunnerError, match="indexed sha changed"):
        go(db, org, resume=run_id)
    patch_cfg("UPDATE eval_runs SET config = jsonb_set(config, '{indexed_sha}', '[]') "
              "WHERE id = :r")
    patch_cfg("UPDATE eval_runs SET config = jsonb_set(config, '{prompts,chat}', '\"0\"') "
              "WHERE id = :r")
    with pytest.raises(RunnerError, match="chat prompt version changed"):
        go(db, org, resume=run_id)
    assert db.get(EvalRun, run_id).status == "failed"  # a refused resume leaves the run alone
    with pytest.raises(RunnerError, match="run not found"):
        go(db, org, resume=uuid.uuid4())
    patch_cfg("UPDATE eval_runs SET config = jsonb_set(config, '{prompts,chat}', "
              "to_jsonb(CAST(:v AS text))) WHERE id = :r", v=chat_runner.PROMPT_VERSION)
    with pytest.raises(RunnerError, match="--dry-run cannot"):
        go(db, org, resume=run_id, dry_run=True)
    go(db, org, resume=run_id)
    with pytest.raises(RunnerError, match="already completed"):
        go(db, org, resume=run_id)


def test_resume_running_only_when_idle(db, world):
    org, _ = world
    run_id = go(db, org)["run_id"]
    db.execute(text("UPDATE eval_runs SET status='running', finished_at=NULL WHERE id=:r"),
               {"r": run_id})
    db.execute(text("DELETE FROM eval_results WHERE eval_run_id=:r AND eval_case_id IN "
                    "(SELECT id FROM eval_cases WHERE slug='c5-off-answered')"), {"r": run_id})
    db.commit()
    with pytest.raises(RunnerError, match="recent activity"):
        go(db, org, resume=run_id)
    go(db, org, resume=run_id, idle_seconds=0)
    db.expire_all()
    assert db.get(EvalRun, run_id).status == "completed" and len(results(db, run_id)) == 5


def test_resume_keeps_original_stamp(db, world):
    org, _ = world
    out = go(db, org, limit=3, code_sha="orig")
    db.execute(text("UPDATE eval_runs SET status='failed' WHERE id=:r"), {"r": out["run_id"]})
    db.commit()
    before = db.get(EvalRun, out["run_id"]).config
    go(db, org, resume=out["run_id"], code_sha="changed")
    db.expire_all()
    run = db.get(EvalRun, out["run_id"])
    assert run.config == before and run.config["code_sha"] == "orig"
    assert run.config["n_cases"] == 3 and run.status == "completed"


def test_each_result_committed_immediately_on_crash(db, world):
    org, _ = world

    def fn(q):
        if q.startswith("beta"):
            raise RuntimeError(f"kaboom {SECRET}")
        return default_answer(q)

    with pytest.raises(RunFailed):
        go(db, org, fn=fn)
    with SessionLocal() as other:
        run = other.scalar(select(EvalRun))
        assert run.status == "failed" and SECRET not in run.summary["error"]
        slugs = set(other.scalars(
            select(EvalCase.slug).join(EvalResult, EvalResult.eval_case_id == EvalCase.id)))
        assert slugs == {"c1-alpha"}  # finished before the crash, still in the DB
        assert other.scalar(select(func.count()).select_from(EvalRun).where(
            EvalRun.status == "running")) == 0


def test_run_row_running_before_first_llm_call(db, world):
    org, _ = world
    seen = []

    def fn(q):
        if not seen:
            with SessionLocal() as other:
                seen.append(other.scalars(select(EvalRun.status)).all())
        return default_answer(q)

    go(db, org, fn=fn)
    assert seen == [["running"]]


def test_results_committed_per_case_while_running(db, world):
    org, _ = world
    seen = []

    def fn(q):
        with SessionLocal() as other:
            seen.append(other.scalar(select(func.count()).select_from(EvalResult)))
        return default_answer(q)

    go(db, org, fn=fn)
    assert seen[0] < seen[1] < seen[2]  # earlier cases were already visible to other sessions


def test_stamp_contains_chat_fields(db, world):
    org, _ = world
    run = db.get(EvalRun, go(db, org, code_sha="abc")["run_id"])
    ch = run.config["chat"]
    s = get_settings()
    assert ch["providers"] == ["scripted:scripted-model"]
    assert ch["prompt_version"] == chat_runner.PROMPT_VERSION == run.config["prompts"]["chat"]
    assert ch["max_answer_tokens"] == chat_runner.MAX_ANSWER_TOKENS
    assert (ch["top_k"], ch["max_distance"]) == (s.chat_top_k, s.chat_max_distance)
    assert run.config["code_sha"] == "abc" and "scripted:scripted-model" in run.agent_version
    assert run.config["embedder"]["name"] == EMB.name
    assert "top_k=" in run.agent_version
    cfg, _ = build_stamp(
        code_sha=None, indexed_shas=[], embedder_name="m", embedder_model="m", embedder_dim=1,
        rrf_k=1, vec_weight=1.0, fts_weight=1.0, rerank=False, chat_prompt_version="1",
        pr_review_prompt_version="1", set_name="s", split="all", ks=(), k=1, n_cases=1)
    assert "chat" not in cfg  # retrieval stamps unchanged


# ---- privacy, providers ---------------------------------------------------------------------


def test_private_repo_public_only_provider_exit_2_before_run_row(db, world, monkeypatch, capsys):
    org, repo = world
    repo.is_private = True
    db.commit()
    prov = Scripted(default_answer, policy="public_only", name="groq")
    with pytest.raises(RunnerError, match="private repository"):
        go(db, org, provider=prov)
    assert count(db, EvalRun) == 0 and prov.questions == []
    monkeypatch.setattr(chat_runner, "get_llm", lambda: router_for(prov))
    assert chat_runner.main(["--org", str(org.id), "--allow-fake"]) == 2
    assert "private repository" in capsys.readouterr().err
    assert count(db, EvalRun) == 0 and prov.questions == []


def test_public_repo_with_public_only_provider_runs(db, world):
    org, _ = world
    prov = Scripted(default_answer, policy="public_only", name="groq")
    out = go(db, org, provider=prov)
    assert out["status"] == "completed" and len(prov.questions) == 3


def test_no_provider_configured_exit_2(db, world):
    org, _ = world
    with pytest.raises(RunnerError, match="no LLM provider is eligible"):
        run_chat_eval(db, org.id, router=LLMRouter([], limits=LimitManager()), embedder=EMB,
                      allow_fake=True)
    assert count(db, EvalRun) == 0


def test_fake_only_chain_refused_without_allow_fake(db, world, monkeypatch, capsys):
    class RealNamed(FakeEmbedder):
        @property
        def name(self):
            return "real-embedder"

    org, _ = world
    router = router_for(FakeLLM())
    with pytest.raises(RunnerError, match="fake-only"):
        run_chat_eval(db, org.id, router=router, embedder=RealNamed())
    assert count(db, EvalRun) == 0
    with pytest.raises(RunnerError, match="embedder"):
        run_chat_eval(db, org.id, router=router, embedder=EMB)
    monkeypatch.setattr(chat_runner, "get_llm", lambda: FakeLLM())
    assert chat_runner.main(["--org", str(org.id)]) == 2
    assert "fake" in capsys.readouterr().err
    assert count(db, EvalRun) == 0


# ---- dry run, limit, split, sleep ------------------------------------------------------------


def test_dry_run_no_row_no_llm(db, world, monkeypatch, capsys):
    org, _ = world
    prov = Scripted(default_answer)
    out = go(db, org, provider=prov, dry_run=True)
    assert out["dry_run"] and out["n"] == 5 and prov.questions == []
    by = {c["id"]: c for c in out["cases"]}
    assert by["c3-weak"]["status"] == "weak" and by["c3-weak"]["est_tokens"] == 0
    assert by["c1-alpha"]["est_tokens"] > chat_runner.MAX_ANSWER_TOKENS
    assert out["llm_cases"] == 3 and out["est_tokens"] == sum(c["est_tokens"] for c in out["cases"])
    assert out["eligible"] == {"public": ["scripted:scripted-model"]}
    assert count(db, EvalRun) == 0 and count(db, EvalResult) == 0
    assert llm_store.usage_today(db, org.id) == 0
    monkeypatch.setattr(chat_runner, "get_llm", lambda: router_for(prov))
    assert chat_runner.main(["--org", str(org.id), "--allow-fake", "--dry-run"]) == 0
    printed = capsys.readouterr().out
    assert "dry run" in printed and "UNIQUE_CHUNK_BODY_MARKER" not in printed
    assert count(db, EvalRun) == 0 and prov.questions == []


def test_limit_and_split(db, world):
    org, _ = world
    out = go(db, org, limit=2)
    assert set(results(db, out["run_id"])) == {"c1-alpha", "c2-beta"}
    assert db.get(EvalRun, out["run_id"]).config["n_cases"] == 2
    out = go(db, org, split="heldout")
    assert set(results(db, out["run_id"])) == {"c3-weak", "c4-off-weak", "c5-off-answered"}
    assert set(out["summary"]["per_split"]) == {"heldout"} and out["summary"]["split"] == "heldout"
    out = go(db, org, split="heldout", limit=1)
    assert set(results(db, out["run_id"])) == {"c3-weak"}
    with pytest.raises(RunnerError, match="--limit"):
        go(db, org, limit=0)
    with pytest.raises(RunnerError, match="unknown split"):
        go(db, org, split="nope")


def test_sleep_only_between_llm_cases(db, world):
    org, _ = world
    slept = []
    go(db, org, sleep=2.5, sleep_fn=slept.append)
    assert slept and all(x == 2.5 for x in slept) and len(slept) <= 3
    with pytest.raises(RunnerError, match="--sleep"):
        go(db, org, sleep=-1)


# ---- isolation -----------------------------------------------------------------------------


def test_org_isolation(db, world, make_user, make_org, make_repo):
    org, _ = world
    other = make_org(make_user("oth"))
    orepo = make_repo(other, "other/app")
    orepo.is_private = False
    db.commit()
    seed_chunks(db, other, orepo)
    seed_set(db, other, name="their-chat")
    seed_set(db, other, name="their-retrieval", kind="retrieval")
    out = go(db, org)
    assert db.scalar(select(func.count()).select_from(EvalRun).where(
        EvalRun.org_id == other.id)) == 0
    assert db.scalar(select(func.count()).select_from(EvalResult).where(
        EvalResult.org_id == other.id)) == 0
    assert llm_store.usage_today(db, other.id) == 0
    with pytest.raises(RunnerError, match="repository not found"):
        go(db, org, repo_id=orepo.id)
    with pytest.raises(RunnerError, match="eval set not found"):
        go(db, org, set_name="their-chat")
    with pytest.raises(RunnerError, match="expected 'chat'"):
        go(db, other, set_name="their-retrieval")
    with pytest.raises(RunnerError, match="organization not found"):
        run_chat_eval(db, uuid.uuid4(), embedder=EMB, allow_fake=True)
    with pytest.raises(RunnerError, match="run not found"):
        go(db, other, set_name="their-chat", resume=out["run_id"])  # another org's run
    assert count(db, EvalRun) == 1
    assert db.get(EvalRun, out["run_id"]).status == "completed"


def test_retrieval_runner_rejects_chat_set(db, world):
    from app.evals.runner import run_eval

    org, _ = world
    with pytest.raises(RunnerError, match="expected 'retrieval'"):
        run_eval(db, org.id, set_name="chat-core", embedder=EMB, allow_fake=True)


# ---- compare -------------------------------------------------------------------------------


def test_compare_deltas_flips_and_stamp_warning(db, world):
    org, _ = world
    first = go(db, org)["run_id"]
    assert chat_runner.compare_chat(db, org.id, first) is None
    db.execute(text("UPDATE eval_runs SET started_at = :t WHERE id = :i"),
               {"t": datetime.now(UTC) - timedelta(minutes=30), "i": first})
    db.commit()

    def worse(q):
        if q.startswith("alpha widget handler"):
            return "A different answer without citations."
        return default_answer(q)

    cur = go(db, org, fn=worse)["run_id"]
    c = chat_runner.compare_chat(db, org.id, cur)
    assert c["previous_run_id"] == str(first)
    assert c["flipped"]["cited_expected"] == {"gained": [], "lost": ["c1-alpha"]}
    assert c["flipped"]["refusal_correct"] == {"gained": [], "lost": []}
    assert c["deltas"]["cited_expected_rate"] == pytest.approx(-1 / 3)
    assert c["deltas"]["refusal_correct_rate"] == 0 and c["comparable"]
    out = chat_runner.format_compare(c)
    assert "c1-alpha" in out and "WARNING" not in out

    for path, val in (("chat,prompt_version", '"0"'), ("chat,providers", '["x:y"]'),
                      ("indexed_sha", '["zzz"]')):
        db.execute(text(f"UPDATE eval_runs SET config = jsonb_set(config, '{{{path}}}', "
                        f"CAST(:v AS jsonb)) WHERE id = :r"), {"v": val, "r": first})
    db.commit()
    db.expire_all()
    c = chat_runner.compare_chat(db, org.id, cur)
    assert set(c["stamp_differs"]) == {"indexed_sha", "provider chain", "prompt version"}
    assert "scores are not directly comparable" in chat_runner.format_compare(c)
    assert "no previous" in chat_runner.format_compare(None)


# ---- CLI / output --------------------------------------------------------------------------


def test_cli_json_and_no_leaks(db, world, monkeypatch, capsys):
    org, _ = world
    prov = Scripted(default_answer)
    monkeypatch.setattr(chat_runner, "get_llm", lambda: router_for(prov))
    assert chat_runner.main(["--org", str(org.id), "--allow-fake", "--json", "--compare",
                             "previous"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["status"] == "completed" and data["n"] == 5 and data["compare"] is None
    assert chat_runner.main(["--org", str(org.id), "--allow-fake"]) == 0
    printed = capsys.readouterr().out
    assert "UNIQUE_CHUNK_BODY_MARKER" not in printed and "secret_code" not in printed
    assert "You are Warden" not in printed
    run_id = uuid.UUID(data["run_id"])
    dump = json.dumps([r.judge for r in results(db, run_id).values()]
                      + [db.get(EvalRun, run_id).summary, db.get(EvalRun, run_id).config])
    assert "UNIQUE_CHUNK_BODY_MARKER" not in dump and "You are Warden" not in dump
    for r in results(db, run_id).values():
        assert "UNIQUE_CHUNK_BODY_MARKER" not in (r.answer_excerpt or "")
        assert "<source" not in (r.answer_excerpt or "")


def test_answer_excerpt_redacted_and_capped(db, world):
    org, _ = world
    out = go(db, org, fn=lambda q: f"token {SECRET} " + "x" * 6000
             if q.startswith("alpha widget h") else default_answer(q))
    ex = results(db, out["run_id"])["c1-alpha"].answer_excerpt
    assert SECRET not in ex and len(ex) == 4000


def test_bad_input_exit_2(db, world):
    org, _ = world
    assert chat_runner.main(["--org", str(org.id), "--allow-fake", "--set", "nope"]) == 2
    assert chat_runner.main(["--org", str(uuid.uuid4()), "--allow-fake"]) == 2
    assert chat_runner.main(["--org", str(org.id), "--allow-fake", "--repo",
                             str(uuid.uuid4())]) == 2
    assert chat_runner.main(["--org", str(org.id), "--allow-fake", "--limit", "0"]) == 2
    assert count(db, EvalRun) == 0


def test_cli_crash_exit_1(db, world, monkeypatch, capsys):
    org, _ = world
    prov = Scripted(lambda q: RuntimeError("boom") if q.startswith("beta") else default_answer(q))
    monkeypatch.setattr(chat_runner, "get_llm", lambda: router_for(prov))
    assert chat_runner.main(["--org", str(org.id), "--allow-fake"]) == 1
    assert "--resume" in capsys.readouterr().err


# ---- loader / cases file ---------------------------------------------------------------------


def _write(tmp_path, cases):
    p = tmp_path / "c.jsonl"
    p.write_text("\n".join(json.dumps(c) for c in cases) + "\n", encoding="utf-8")
    return p


def test_load_cases_refusal_rules(tmp_path):
    ok = {"id": "r", "question": "cooking?", "expect_refusal": True, "split": "heldout"}
    assert load_cases(_write(tmp_path, [ok]), allow_refusal=True)[0]["id"] == "r"
    with pytest.raises(CasesError, match="only allowed in a chat set"):
        load_cases(_write(tmp_path, [ok]))
    for bad in (
        {"id": "x", "question": "q"},  # no path, no expect_refusal
        {"id": "x", "question": "q", "expect_refusal": False},
        {"id": "x", "question": "q", "expect_path": "a.py"},
    ):
        with pytest.raises(CasesError, match="expected_path"):
            load_cases(_write(tmp_path, [bad]), allow_refusal=True)
    with pytest.raises(CasesError, match="must not have 'expected_path'"):
        load_cases(_write(tmp_path, [{**ok, "expected_path": "a.py"}]), allow_refusal=True)
    with pytest.raises(CasesError, match="true or false"):
        load_cases(_write(tmp_path, [{**ok, "expect_refusal": "yes"}]), allow_refusal=True)


def test_loader_chat_kind(db, make_user, make_org, tmp_path):
    org = make_org(make_user("own"))
    p = _write(tmp_path, [
        {"id": "in", "question": "q1", "expected_path": "a.py", "split": "tune"},
        {"id": "off", "question": "q2", "expect_refusal": True, "split": "heldout"},
    ])
    assert load_file(db, org.id, p, set_name="chat-core", kind="chat")["created"] == 2
    assert db.scalar(select(EvalSet.kind).where(EvalSet.org_id == org.id)) == "chat"
    rows = {c.slug: c for c in db.scalars(select(EvalCase).where(EvalCase.org_id == org.id))}
    assert rows["off"].expected_chunks == [] and rows["off"].spec == {"expect_refusal": True}
    assert rows["in"].spec == {} and rows["in"].expected_chunks[0]["path"] == "a.py"
    got = {c["id"]: c for c in load_cases_from_db(db, org.id, "chat-core")}
    assert got["off"]["expect_refusal"] is True and got["off"]["expected_path"] is None
    assert "expect_refusal" not in got["in"]
    assert load_file(db, org.id, p, set_name="chat-core", kind="chat")["unchanged"] == 2
    with pytest.raises(CasesError):  # a retrieval load never accepts refusal cases
        load_file(db, org.id, p, set_name="retrieval-core")
    other = _write(tmp_path, [{"id": "z", "question": "q", "expected_path": "a"}])
    with pytest.raises(LoaderError, match="already exists with kind"):
        load_file(db, org.id, other, set_name="chat-core")  # kind defaults to retrieval


def test_real_chat_cases_file_and_cli(db, make_user, make_org, capsys):
    org = make_org(make_user("own"))
    base = load_cases(loader.DEFAULT_CASES)
    chat = load_cases(loader.DEFAULT_CHAT_CASES, allow_refusal=True)
    assert len(chat) == 39 and chat[:33] == base
    off = chat[33:]
    assert len(off) == 6 and all(
        c["expect_refusal"] is True and c["split"] == "heldout" and "expected_path" not in c
        for c in off)
    assert build_chat_cases.main(["--check"]) == 0  # file in sync with its generator
    assert Path(loader.DEFAULT_CHAT_CASES).read_bytes().count(b"\r") == 0
    assert loader.main(["--org", str(org.id), "--kind", "chat", "--set", "chat-core", "--cases",
                        str(loader.DEFAULT_CHAT_CASES), "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["created"] == 39
    assert loader.main(["--org", str(org.id), "--kind", "chat", "--json"]) == 0  # defaults
    assert json.loads(capsys.readouterr().out)["unchanged"] == 39
    assert db.scalar(select(EvalSet.kind).where(EvalSet.org_id == org.id)) == "chat"


def test_rescore_refusals_dry_run_then_apply_and_org_scoped(db, world):
    from sqlalchemy.orm.attributes import flag_modified

    from app.evals.rescore_refusals import rescore

    org, _ = world
    out = go(db, org, fn=lambda q: "I’m sorry, but the provided sources do not contain that."
             if q.startswith("alpha widget poem") else default_answer(q))
    res = results(db, out["run_id"])["c5-off-answered"]
    assert res.judge["chat"]["refused"] is True  # the fixed scorer already catches it
    res.judge["chat"]["refused"] = False  # simulate a stale, pre-fix score
    res.judge["chat"]["refusal_correct"] = False
    flag_modified(res, "judge")
    db.commit()

    dry = rescore(db, org.id, out["run_id"], apply=False)
    assert [c["case"] for c in dry["changed"]] == ["c5-off-answered"]
    db.refresh(res)
    assert res.judge["chat"]["refused"] is False  # dry-run wrote nothing

    rescore(db, org.id, out["run_id"], apply=True)
    db.refresh(res)
    assert res.judge["chat"]["refused"] is True
    assert res.judge["chat"]["refusal_correct"] is True
    assert rescore(db, org.id, out["run_id"], apply=False)["changed"] == []

    with pytest.raises(SystemExit):
        rescore(db, uuid.uuid4(), out["run_id"], apply=False)
