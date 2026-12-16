"""Retrieval eval runner: persistence, scoring parity, isolation, failure handling, compare."""
import json
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import func, select, text

from app.db import SessionLocal
from app.evals import retrieval, runner
from app.evals.runner import RunFailed, RunnerError, build_stamp, run_eval
from app.models import Chunk, Document, EvalCase, EvalResult, EvalRun, EvalSet
from app.services.embeddings import FakeEmbedder
from app.services.search import SearchError

EMB = FakeEmbedder()
SECRET_BODY = "UNIQUE_CHUNK_BODY_MARKER def secret_code(): pass"

# (slug, question, path, symbol, split, indexed text)
DOCS = [
    ("alpha", "alpha widget handler", "a.py", "alpha_fn", "tune"),
    ("beta", "beta gadget parser", "b.py", "beta_fn", "tune"),
    ("gamma", "gamma router logic", "c.py", "gamma_fn", "heldout"),
    ("miss", "completely unrelated zzzz topic", "nowhere.py", None, "heldout"),
]


def add_chunk(db, org, repo, path, body, symbol=None):
    doc = Document(org_id=org.id, repository_id=repo.id, source_type="code", path=path,
                   content_hash=uuid.uuid4().hex, commit_sha="a" * 40)
    db.add(doc)
    db.flush()
    db.add(Chunk(org_id=org.id, document_id=doc.id, text=body, symbol=symbol, start_line=1,
                 end_line=5, embedding=EMB.embed([body])[0], embedding_model=EMB.name))
    db.commit()


def seed_set(db, org, name="retrieval-core", kind="retrieval", docs=DOCS):
    es = EvalSet(org_id=org.id, name=name, kind=kind)
    db.add(es)
    db.flush()
    for slug, q, path, sym, split in docs:
        db.add(EvalCase(
            org_id=org.id, eval_set_id=es.id, slug=slug, question=q, split=split,
            expected_chunks=[{"path": path, "symbol": sym, "line_range": None}],
        ))
    db.commit()
    return es


def seed_repo_chunks(db, org, repo):
    for _slug, q, path, sym, _ in DOCS[:3]:
        add_chunk(db, org, repo, path, f"{q} {SECRET_BODY}", symbol=sym)
    add_chunk(db, org, repo, "other.py", "something else entirely")


@pytest.fixture
def world(db, make_user, make_org, make_repo):
    org = make_org(make_user("own"))
    repo = make_repo(org)
    seed_repo_chunks(db, org, repo)
    seed_set(db, org)
    return org, repo


def go(db, org, **kw):
    kw.setdefault("allow_fake", True)
    kw.setdefault("embedder", EMB)
    return run_eval(db, org.id, **kw)


def results_by_slug(db, run_id):
    rows = db.execute(
        select(EvalCase.slug, EvalResult)
        .join(EvalResult, EvalResult.eval_case_id == EvalCase.id)
        .where(EvalResult.eval_run_id == run_id)
    ).all()
    return {s: r for s, r in rows}


def test_run_persists_and_matches_recomputation(db, world):
    org, repo = world
    out = go(db, org, repo_id=repo.id)
    runs = db.scalars(select(EvalRun).where(EvalRun.org_id == org.id)).all()
    assert len(runs) == 1 and runs[0].status == "completed" and runs[0].finished_at
    res = results_by_slug(db, runs[0].id)
    assert set(res) == {c[0] for c in DOCS}
    cases = {c["id"]: c for c in retrieval_cases(db, org)}
    n_hit = 0
    mrr = 0.0
    for slug, r in res.items():
        hits = retrieval.hybrid_search(db, org.id, cases[slug]["question"], k=10,
                                       repository_id=repo.id, embedder=EMB)
        full = retrieval.first_hit_rank(cases[slug], hits)
        rank = full if full and full <= 5 else None
        assert r.rank == rank and r.retrieval_hit == (rank is not None)
        assert r.rank != 0
        assert r.judge["retrieval"]["full_rank"] == full
        assert r.judge["retrieval"]["split"] == cases[slug]["split"]
        assert r.faithfulness_score is None and r.answer_excerpt is None and r.error is None
        n_hit += rank is not None
        mrr += 1 / rank if rank else 0
    s = runs[0].summary
    assert s["n"] == 4 and s["hits"] == n_hit and s["hit_rate"] == n_hit / 4
    assert s["mrr"] == pytest.approx(mrr / 4) and s["k"] == 5 and s["split"] == "all"
    assert set(s["recall"]) == {"1", "3", "5", "10"}
    assert set(s["per_split"]) == {"tune", "heldout"}
    assert s["per_split"]["tune"]["n"] == 2 and s["per_split"]["heldout"]["n"] == 2
    assert out["summary"] == s
    assert s["hits"] >= 1  # sanity: the seeded data is actually findable


def retrieval_cases(db, org):
    from app.evals.loader import load_cases_from_db

    return load_cases_from_db(db, org.id)


def test_reproduces_file_runner_scoring(db, world):
    org, repo = world
    cases = retrieval_cases(db, org)
    ref = retrieval.run(db, org.id, cases, k=5, ks=(1, 3, 5, 10), repo_id=repo.id, embedder=EMB)
    out = go(db, org, repo_id=repo.id)
    assert out["report"]["results"] == ref["results"]
    for key in ("n", "hits", "hit_rate", "mrr", "recall"):
        assert out["summary"][key] == ref[key]


def test_two_runs_identical_summaries(db, world):
    org, repo = world
    a = go(db, org)
    b = go(db, org)
    assert a["run_id"] != b["run_id"]
    assert db.scalar(select(func.count()).select_from(EvalRun)) == 2
    assert a["summary"] == b["summary"]


def test_split_filter(db, world):
    org, _ = world
    out = go(db, org, split="heldout")
    assert out["summary"]["n"] == 2 and set(out["summary"]["per_split"]) == {"heldout"}
    assert set(results_by_slug(db, out["run_id"])) == {"gamma", "miss"}
    run = db.get(EvalRun, out["run_id"])
    assert run.config["split"] == "heldout" and run.config["n_cases"] == 2


def test_org_isolation(db, world, make_user, make_org, make_repo):
    org, repo = world
    other = make_org(make_user("oth"))
    orepo = make_repo(other, "other/app")
    seed_repo_chunks(db, other, orepo)
    seed_set(db, other, name="private-set")
    seed_set(db, other, name="chat-set", kind="chat")
    go(db, org)
    assert db.scalar(
        select(func.count()).select_from(EvalRun).where(EvalRun.org_id == other.id)
    ) == 0
    assert db.scalar(
        select(func.count()).select_from(EvalResult).where(EvalResult.org_id == other.id)
    ) == 0
    with pytest.raises(RunnerError, match="repository not found"):
        go(db, org, repo_id=orepo.id)
    with pytest.raises(RunnerError, match="eval set not found"):
        go(db, org, set_name="private-set")  # other org's set
    with pytest.raises(RunnerError, match="expected 'retrieval'"):
        go(db, other, set_name="chat-set")
    with pytest.raises(RunnerError, match="eval set not found"):
        go(db, org, set_name="nope")
    with pytest.raises(RunnerError, match="organization not found"):
        run_eval(db, uuid.uuid4(), embedder=EMB, allow_fake=True)
    assert db.scalar(select(func.count()).select_from(EvalRun)) == 1


def test_per_case_search_error_is_recorded_miss(db, world, monkeypatch):
    org, _ = world
    real = retrieval.hybrid_search
    calls = {"n": 0}

    def flaky(*a, **kw):
        calls["n"] += 1
        if calls["n"] == 2:
            raise SearchError(500, "boom token=ghp_abcdefghijklmnopqrstuvwxyz0123456789")
        return real(*a, **kw)

    monkeypatch.setattr(retrieval, "hybrid_search", flaky)
    out = go(db, org)
    run = db.get(EvalRun, out["run_id"])
    assert run.status == "completed" and run.summary["errors"] == 1
    errs = [r for r in results_by_slug(db, run.id).values() if r.error]
    assert len(errs) == 1
    assert errs[0].retrieval_hit is False and errs[0].rank is None
    assert "ghp_abcdefghijklmnopqrstuvwxyz0123456789" not in errs[0].error
    assert run.summary["n"] == 4


def test_crash_marks_failed_and_main_returns_1(db, world, monkeypatch, capsys):
    org, _ = world
    real = retrieval.hybrid_search
    calls = {"n": 0}

    def crash(*a, **kw):
        calls["n"] += 1
        if calls["n"] == 2:
            raise RuntimeError("kaboom ghp_abcdefghijklmnopqrstuvwxyz0123456789")
        return real(*a, **kw)

    monkeypatch.setattr(retrieval, "hybrid_search", crash)
    with pytest.raises(RunFailed):
        go(db, org)
    db.expire_all()
    run = db.scalar(select(EvalRun))
    assert run.status == "failed" and run.finished_at is not None
    assert "kaboom" in run.summary["error"]
    assert "ghp_abcdefghijklmnopqrstuvwxyz0123456789" not in run.summary["error"]
    assert db.scalar(select(func.count()).select_from(EvalResult)) == 0

    calls["n"] = 0
    rc = runner.main(["--org", str(org.id), "--allow-fake"])
    assert rc == 1
    assert "ghp_abcdefghijklmnopqrstuvwxyz0123456789" not in capsys.readouterr().err
    with SessionLocal() as s:
        assert s.scalar(
            select(func.count()).select_from(EvalRun).where(EvalRun.status == "running")
        ) == 0


def test_running_row_committed_before_scoring(db, world, monkeypatch):
    org, _ = world
    seen = []
    real = retrieval.hybrid_search

    def spy(*a, **kw):
        if not seen:
            with SessionLocal() as other:
                seen.append(other.scalars(select(EvalRun.status)).all())
        return real(*a, **kw)

    monkeypatch.setattr(retrieval, "hybrid_search", spy)
    go(db, org)
    assert seen == [["running"]]


def stamp_kwargs(**over):
    kw = dict(
        code_sha="abc123", indexed_shas=["b" * 40, None, "a" * 40], embedder_name="m",
        embedder_model="mm", embedder_dim=8, rrf_k=10, vec_weight=1.0, fts_weight=0.75,
        rerank=False, chat_prompt_version="3", pr_review_prompt_version="1",
        set_name="retrieval-core", split="all", ks=(5, 1, 3), k=5, n_cases=4,
    )
    kw.update(over)
    return kw


def test_build_stamp_deterministic_and_complete():
    a = build_stamp(**stamp_kwargs())
    assert a == build_stamp(**stamp_kwargs())
    cfg, line = a
    assert cfg["code_sha"] == "abc123" and cfg["indexed_sha"] == ["a" * 40, "b" * 40]
    assert cfg["embedder"] == {"name": "m", "model": "mm", "dim": 8}
    assert cfg["search"] == {"rrf_k": 10, "vec_weight": 1.0, "fts_weight": 0.75, "rerank": False}
    assert cfg["prompts"] == {"chat": "3", "pr_review": "1"}
    assert (cfg["set"], cfg["split"], cfg["ks"], cfg["k"], cfg["n_cases"]) == (
        "retrieval-core", "all", [1, 3, 5], 5, 4)
    assert "abc123" in line and "rrf=10" in line and "rerank=off" in line
    assert build_stamp(**stamp_kwargs(code_sha=None))[0]["code_sha"] == "unknown"
    assert build_stamp(**stamp_kwargs(indexed_shas=[]))[0]["indexed_sha"] == []


def test_stamp_recorded_from_real_settings(db, world, monkeypatch):
    org, repo = world
    monkeypatch.setenv("WARDEN_GIT_SHA", "envsha")
    repo.last_indexed_sha = "c" * 40
    db.commit()
    cfg = db.get(EvalRun, go(db, org, repo_id=repo.id)["run_id"]).config
    assert cfg["code_sha"] == "envsha" and cfg["indexed_sha"] == ["c" * 40]
    assert cfg["embedder"]["name"] == EMB.name and cfg["embedder"]["dim"] == EMB.dim
    assert cfg["search"]["rrf_k"] == runner.search_mod.RRF_K
    cfg2 = db.get(EvalRun, go(db, org, code_sha="flag")["run_id"]).config
    assert cfg2["code_sha"] == "flag"


def _age(db, run_id, minutes):
    db.execute(text("UPDATE eval_runs SET started_at = :t WHERE id = :i"),
               {"t": datetime.now(UTC) - timedelta(minutes=minutes), "i": run_id})
    db.commit()


def test_compare_previous_same_set_split_org(db, world, make_user, make_org, make_repo):
    org, repo = world
    other = make_org(make_user("oth"))
    orepo = make_repo(other, "other/app")
    seed_repo_chunks(db, other, orepo)
    seed_set(db, other)
    foreign = go(db, other)["run_id"]
    _age(db, foreign, 50)
    other_split = go(db, org, split="tune")["run_id"]
    _age(db, other_split, 40)
    prev = go(db, org)["run_id"]
    _age(db, prev, 30)
    cur = go(db, org)["run_id"]
    got = runner.previous_run(db, org.id, cur)
    assert got is not None and got.id == prev
    assert runner.previous_run(db, org.id, other_split) is None

    c = runner.compare(db, org.id, cur)
    assert c["previous_run_id"] == str(prev)
    assert c["deltas"]["hit_rate"] == 0 and c["gained"] == [] and c["lost"] == []
    assert c["comparable"] and "WARNING" not in runner.format_compare(c)

    # flip one case in the previous run and change the stamp
    case_id = db.scalar(select(EvalCase.id).where(EvalCase.org_id == org.id,
                                                  EvalCase.slug == "alpha"))
    now_hit = db.scalar(select(EvalResult.retrieval_hit).where(
        EvalResult.eval_run_id == cur, EvalResult.eval_case_id == case_id))
    db.execute(text("UPDATE eval_results SET retrieval_hit = :h WHERE eval_run_id = :r "
                    "AND eval_case_id = :c"), {"h": not now_hit, "r": prev, "c": case_id})
    db.execute(text("UPDATE eval_runs SET config = jsonb_set(config, '{indexed_sha}', "
                    "'[\"zzz\"]') WHERE id = :r"), {"r": prev})
    db.commit()
    db.expire_all()
    c = runner.compare(db, org.id, cur)
    assert (c["gained"] if now_hit else c["lost"]) == ["alpha"]
    assert c["stamp_differs"] == ["indexed_sha"]
    out = runner.format_compare(c)
    assert "scores are not directly comparable" in out and "alpha" in out

    db.execute(text("UPDATE eval_runs SET config = jsonb_set(config, '{embedder,name}', "
                    "'\"other\"') WHERE id = :r"), {"r": prev})
    db.execute(text("UPDATE eval_runs SET config = jsonb_set(config, '{search,rrf_k}', "
                    "'99') WHERE id = :r"), {"r": prev})
    db.commit()
    db.expire_all()
    assert set(runner.compare(db, org.id, cur)["stamp_differs"]) == {
        "indexed_sha", "embedder", "search params"}
    assert "no previous" in runner.format_compare(runner.compare(db, other.id, foreign))


def test_fake_embedder_refused_without_flag(db, world, capsys):
    org, _ = world
    with pytest.raises(RunnerError, match="fake"):
        run_eval(db, org.id, embedder=EMB)
    assert db.scalar(select(func.count()).select_from(EvalRun)) == 0
    assert runner.main(["--org", str(org.id)]) == 2
    assert "fake" in capsys.readouterr().err
    assert runner.main(["--org", str(org.id), "--allow-fake"]) == 0


def test_no_chunk_text_leaks(db, world, capsys):
    org, repo = world
    out = go(db, org)
    assert runner.main(["--org", str(org.id), "--allow-fake", "--compare", "previous"]) == 0
    printed = capsys.readouterr().out
    assert "UNIQUE_CHUNK_BODY_MARKER" not in printed and "secret_code" not in printed
    dump = json.dumps(
        [r.judge for r in results_by_slug(db, out["run_id"]).values()]
        + [db.get(EvalRun, out["run_id"]).summary, db.get(EvalRun, out["run_id"]).config]
    )
    assert "UNIQUE_CHUNK_BODY_MARKER" not in dump and "secret_code" not in dump
    assert db.scalar(select(func.count()).select_from(EvalResult).where(
        EvalResult.answer_excerpt.is_not(None))) == 0


def test_json_output_parses(db, world, capsys):
    org, _ = world
    assert runner.main(["--org", str(org.id), "--allow-fake", "--json", "--compare",
                        "previous", "--split", "tune"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["status"] == "completed" and data["n"] == 2 and data["compare"] is None
    assert data["config"]["split"] == "tune"
    assert runner.main(["--org", str(org.id), "--allow-fake", "--json", "--compare",
                        "previous", "--split", "tune"]) == 0
    assert json.loads(capsys.readouterr().out)["compare"]["deltas"]["hit_rate"] == 0


def test_bad_input_exit_2(db, world, capsys):
    org, _ = world
    assert runner.main(["--org", str(org.id), "--allow-fake", "--set", "nope"]) == 2
    assert runner.main(["--org", str(uuid.uuid4()), "--allow-fake"]) == 2
    assert runner.main(["--org", str(org.id), "--allow-fake", "--ks", "a,b"]) == 2
    assert runner.main(["--org", str(org.id), "--allow-fake", "--repo", str(uuid.uuid4())]) == 2
    assert db.scalar(select(func.count()).select_from(EvalRun)) == 0


def test_rank_never_zero(db, world):
    org, _ = world
    out = go(db, org, k=1, ks=(1,))
    for r in results_by_slug(db, out["run_id"]).values():
        assert r.rank is None or r.rank >= 1
