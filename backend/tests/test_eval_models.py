import uuid

import pytest
from sqlalchemy import inspect, select, text
from sqlalchemy.exc import IntegrityError

from alembic import command
from app.db import engine
from app.models import EvalCase, EvalResult, EvalRun, EvalSet, Repository
from tests.conftest import alembic_config

EVAL_TABLES = {"eval_sets", "eval_cases", "eval_runs", "eval_results"}


@pytest.fixture
def setup(db, make_user, make_org, make_repo):
    org = make_org(make_user("own"))
    return org, make_repo(org, "acme/app")


def _set(db, org, name="s1", kind="retrieval", repo=None):
    s = EvalSet(org_id=org.id, name=name, kind=kind, repository_id=repo.id if repo else None)
    db.add(s)
    db.commit()
    return s


def _case(db, org, es, slug="c1", **kw):
    c = EvalCase(org_id=org.id, eval_set_id=es.id, slug=slug, question="q?", **kw)
    db.add(c)
    db.commit()
    return c


def _run(db, org, es, **kw):
    r = EvalRun(org_id=org.id, eval_set_id=es.id, agent_version="v1", **kw)
    db.add(r)
    db.commit()
    return r


def _result(db, org, run, case, **kw):
    r = EvalResult(org_id=org.id, eval_run_id=run.id, eval_case_id=case.id, **kw)
    db.add(r)
    db.commit()
    return r


def _full(db, org, name="s1"):
    es = _set(db, org, name)
    case = _case(db, org, es)
    run = _run(db, org, es)
    res = _result(db, org, run, case)
    return es, case, run, res


def _rejects(db, obj):
    db.add(obj)
    with pytest.raises(IntegrityError):
        db.commit()
    db.rollback()


def _count(db, model):
    return len(db.scalars(select(model.id)).all())


def test_tables_exist(migrated):
    assert EVAL_TABLES <= set(inspect(engine).get_table_names())


def test_0018_up_down(migrated):
    cfg = alembic_config()
    try:
        command.downgrade(cfg, "0017")
        assert not EVAL_TABLES & set(inspect(engine).get_table_names())
        command.upgrade(cfg, "0018")
        assert EVAL_TABLES <= set(inspect(engine).get_table_names())
        command.downgrade(cfg, "0017")
        assert not EVAL_TABLES & set(inspect(engine).get_table_names())
    finally:
        command.upgrade(cfg, "head")
    assert EVAL_TABLES <= set(inspect(engine).get_table_names())


def test_defaults(db, setup):
    org, _ = setup
    es = _set(db, org)
    case = _case(db, org, es)
    run = _run(db, org, es)
    res = _result(db, org, run, case)
    for o in (es, case, run, res):
        db.refresh(o)
    assert case.split == "tune" and case.expected_chunks == [] and case.spec == {}
    assert run.status == "running" and run.config == {} and run.summary == {}
    assert run.started_at and run.finished_at is None
    assert res.judge == {} and res.rank is None and res.faithfulness_score is None
    assert es.created_at and case.created_at and res.created_at


def test_check_constraints(db, setup):
    org, _ = setup
    es = _set(db, org)
    case = _case(db, org, es)
    run = _run(db, org, es)
    _rejects(db, EvalSet(org_id=org.id, name="bad", kind="bogus"))
    _rejects(db, EvalCase(org_id=org.id, eval_set_id=es.id, slug="x", question="q", split="bad"))
    _rejects(db, EvalRun(org_id=org.id, eval_set_id=es.id, agent_version="v", status="bad"))
    for bad in ({"rank": 0}, {"faithfulness_score": 1.5}, {"faithfulness_score": -0.1}):
        _rejects(db, EvalResult(org_id=org.id, eval_run_id=run.id, eval_case_id=case.id, **bad))
    _result(db, org, run, case, rank=1, faithfulness_score=1.0)
    for k in ("retrieval", "chat", "pr_review"):
        _set(db, org, f"ok-{k}", k)


def test_uniques(db, setup):
    org, _ = setup
    es, case, run, _res = _full(db, org)
    _rejects(db, EvalSet(org_id=org.id, name="s1", kind="chat"))
    _rejects(db, EvalCase(org_id=org.id, eval_set_id=es.id, slug="c1", question="q"))
    _rejects(db, EvalResult(org_id=org.id, eval_run_id=run.id, eval_case_id=case.id))


def test_composite_fks_reject_cross_org(db, setup, make_user, make_org):
    org, _ = setup
    other = make_org(make_user("oth"))
    es, case, run, _res = _full(db, org)
    es_b, case_b, run_b, _ = _full(db, other, "s1")
    # child claims org B but points at a parent in org A
    _rejects(db, EvalCase(org_id=other.id, eval_set_id=es.id, slug="z", question="q"))
    _rejects(db, EvalRun(org_id=other.id, eval_set_id=es.id, agent_version="v"))
    _rejects(db, EvalResult(org_id=other.id, eval_run_id=run.id, eval_case_id=case_b.id))
    _rejects(db, EvalResult(org_id=other.id, eval_run_id=run_b.id, eval_case_id=case.id))
    _rejects(db, EvalResult(org_id=org.id, eval_run_id=run_b.id, eval_case_id=case.id))
    _rejects(db, EvalResult(org_id=org.id, eval_run_id=run.id, eval_case_id=case_b.id))


def test_org_cascade(db, setup):
    org, _ = setup
    _full(db, org)
    db.execute(text("DELETE FROM organizations WHERE id = :i"), {"i": org.id})
    db.commit()
    for m in (EvalSet, EvalCase, EvalRun, EvalResult):
        assert _count(db, m) == 0


def test_eval_set_cascade(db, setup):
    org, _ = setup
    es, *_ = _full(db, org)
    keep, *_ = _full(db, org, "keep")
    db.execute(text("DELETE FROM eval_sets WHERE id = :i"), {"i": es.id})
    db.commit()
    assert [s.id for s in db.scalars(select(EvalSet)).all()] == [keep.id]
    for m in (EvalCase, EvalRun, EvalResult):
        rows = db.scalars(select(m)).all()
        assert len(rows) == 1 and rows[0].org_id == org.id


def test_repository_delete_sets_null(db, setup):
    org, repo = setup
    es = _set(db, org, repo=repo)
    es_id, repo_id = es.id, repo.id
    db.execute(text("DELETE FROM repositories WHERE id = :i"), {"i": repo_id})
    db.commit()
    db.expire_all()
    assert db.get(EvalSet, es_id).repository_id is None
    assert db.get(Repository, repo_id) is None


def test_uuid_ids_generated(db, setup):
    org, _ = setup
    assert isinstance(_set(db, org).id, uuid.UUID)
