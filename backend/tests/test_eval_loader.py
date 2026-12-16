import json
import threading
import uuid
from collections import Counter

import pytest
from sqlalchemy import select

from app.db import SessionLocal
from app.evals import loader
from app.evals.loader import LoaderError, load_cases_from_db, load_file, load_into_db
from app.evals.retrieval import DEFAULT_CASES, CasesError, load_cases
from app.models import EvalCase, EvalSet


@pytest.fixture
def org(db, make_user, make_org):
    return make_org(make_user("own"))


def _write(tmp_path, cases, name="c.jsonl"):
    p = tmp_path / name
    p.write_text("\n".join(json.dumps(c) for c in cases) + "\n", encoding="utf-8")
    return p


def _case(i, **kw):
    return {"id": f"c{i}", "question": f"q{i}?", "expected_path": f"a/{i}.py", **kw}


def _cases(db, org_id):
    return {
        c.slug: c
        for c in db.scalars(select(EvalCase).where(EvalCase.org_id == org_id))
    }


def test_first_load_real_file(db, org):
    s = load_file(db, org.id)
    assert (s["set"], s["created"], s["unchanged"], s["changed"], s["orphaned"]) == (
        "retrieval-core", 33, 0, 0, 0,
    )
    rows = _cases(db, org.id)
    assert len(rows) == 33
    assert Counter(r.split for r in rows.values()) == {"tune": 18, "heldout": 15}
    es = db.scalar(select(EvalSet).where(EvalSet.org_id == org.id))
    assert es.kind == "retrieval" and es.repository_id is None
    r = next(iter(rows.values()))
    assert r.expected_answer is None and r.spec == {}


def test_second_load_unchanged(db, org):
    load_file(db, org.id)
    ids = {s: c.id for s, c in _cases(db, org.id).items()}
    s = load_file(db, org.id)
    assert (s["created"], s["unchanged"], s["changed"], s["updated"]) == (0, 33, 0, 0)
    assert {k: c.id for k, c in _cases(db, org.id).items()} == ids
    assert len(db.scalars(select(EvalSet.id)).all()) == 1


def test_changed_not_overwritten_without_update(db, org, tmp_path):
    p = _write(tmp_path, [_case(1), _case(2)])
    load_file(db, org.id, p)
    p = _write(tmp_path, [_case(1, question="new?"), _case(2)])
    s = load_file(db, org.id, p)
    assert (s["changed"], s["updated"], s["unchanged"]) == (1, 0, 1)
    assert s["changed_slugs"] == ["c1"]
    db.expire_all()
    assert _cases(db, org.id)["c1"].question == "q1?"


def test_update_overwrites_same_row(db, org, tmp_path):
    load_file(db, org.id, _write(tmp_path, [_case(1)]))
    before = _cases(db, org.id)["c1"].id
    p = _write(tmp_path, [_case(1, question="new?", split="heldout")])
    s = load_file(db, org.id, p, update_changed=True)
    assert (s["changed"], s["updated"]) == (1, 1)
    db.expire_all()
    row = _cases(db, org.id)["c1"]
    assert row.id == before and row.question == "new?" and row.split == "heldout"
    assert load_file(db, org.id, p)["unchanged"] == 1


def test_new_slug_created_and_orphan_kept(db, org, tmp_path):
    load_file(db, org.id, _write(tmp_path, [_case(1), _case(2)]))
    s = load_file(db, org.id, _write(tmp_path, [_case(2), _case(3)]))
    assert (s["created"], s["unchanged"], s["orphaned"]) == (1, 1, 1)
    assert s["orphaned_slugs"] == ["c1"]
    assert set(_cases(db, org.id)) == {"c1", "c2", "c3"}


def test_symbol_and_line_range_round_trip(db, org, tmp_path):
    p = _write(
        tmp_path,
        [
            _case(1, expected_symbol="foo", line_range=[3, 9], split="heldout"),
            _case(2),
        ],
    )
    load_file(db, org.id, p)
    rows = _cases(db, org.id)
    assert rows["c1"].expected_chunks == [
        {"path": "a/1.py", "symbol": "foo", "line_range": [3, 9]}
    ]
    assert rows["c2"].expected_chunks == [{"path": "a/2.py", "symbol": None, "line_range": None}]
    assert load_file(db, org.id, p)["unchanged"] == 2


def test_two_orgs_independent(db, make_user, make_org):
    a, b = make_org(make_user("a")), make_org(make_user("b"))
    load_file(db, a.id)
    sb = load_file(db, b.id)
    assert sb["created"] == 33
    assert len(_cases(db, a.id)) == 33 and len(_cases(db, b.id)) == 33
    assert {c.eval_set_id for c in _cases(db, a.id).values()}.isdisjoint(
        {c.eval_set_id for c in _cases(db, b.id).values()}
    )
    assert len(load_cases_from_db(db, a.id)) == 33


def test_repo_scoping(db, org, make_user, make_org, make_repo):
    other = make_org(make_user("oth"))
    foreign = make_repo(other, "x/y")
    mine = make_repo(org, "acme/app")
    with pytest.raises(LoaderError, match="repository not found"):
        load_file(db, org.id, repo_id=foreign.id)
    assert _cases(db, org.id) == {}
    assert db.scalars(select(EvalSet.id)).all() == []
    load_file(db, org.id, repo_id=mine.id)
    es = db.scalar(select(EvalSet).where(EvalSet.org_id == org.id))
    assert es.repository_id == mine.id


def test_unknown_org_refused(db):
    with pytest.raises(LoaderError, match="organization not found"):
        load_file(db, uuid.uuid4())
    assert db.scalars(select(EvalSet.id)).all() == []


def test_malformed_file_writes_nothing(db, org, tmp_path):
    p = tmp_path / "bad.jsonl"
    p.write_text(json.dumps(_case(1)) + "\n{not json\n", encoding="utf-8")
    with pytest.raises(CasesError):
        load_file(db, org.id, p)
    assert db.scalars(select(EvalSet.id)).all() == []
    assert db.scalars(select(EvalCase.id)).all() == []


def test_failure_mid_load_rolls_back(db, org, tmp_path, monkeypatch):
    def boom(c):
        raise RuntimeError("boom")

    monkeypatch.setattr(loader, "_row", boom)
    with pytest.raises(RuntimeError):
        load_into_db(db, org.id, load_cases(DEFAULT_CASES))
    assert db.scalars(select(EvalSet.id)).all() == []


def test_concurrent_double_load(db, org):
    cases = load_cases(DEFAULT_CASES)
    barrier = threading.Barrier(2)
    out, errs = [], []

    def work():
        s = SessionLocal()
        try:
            barrier.wait()
            out.append(load_into_db(s, org.id, cases))
        except Exception as e:  # noqa: BLE001
            errs.append(e)
        finally:
            s.close()

    ts = [threading.Thread(target=work) for _ in range(2)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert errs == []
    assert sum(o["created"] for o in out) == 33
    db.expire_all()
    slugs = [c.slug for c in db.scalars(select(EvalCase).where(EvalCase.org_id == org.id))]
    assert len(slugs) == 33 and len(set(slugs)) == 33
    assert len(db.scalars(select(EvalSet.id)).all()) == 1


def test_load_cases_from_db_round_trip(db, org, make_user, make_org):
    load_file(db, org.id)
    got = load_cases_from_db(db, org.id)
    src = {c["id"]: c for c in load_cases(DEFAULT_CASES)}
    assert {c["id"] for c in got} == set(src)
    for c in got:
        s = src[c["id"]]
        assert c == {
            "id": s["id"], "question": s["question"], "expected_path": s["expected_path"],
            "expected_symbol": s.get("expected_symbol"), "line_range": s.get("line_range"),
            "split": s.get("split", "tune"),
        }
    other = make_org(make_user("oth"))
    assert load_cases_from_db(db, other.id) == []
    assert load_cases_from_db(db, org.id, "nope") == []


def test_cli(db, org, tmp_path, capsys):
    assert loader.main(["--org", str(org.id), "--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["created"] == 33 and out["set"] == "retrieval-core"
    assert loader.main(["--org", str(org.id)]) == 0
    assert "unchanged" in capsys.readouterr().out
    assert loader.main(["--org", str(org.id), "--cases", str(tmp_path / "missing.jsonl")]) == 2
    assert "error:" in capsys.readouterr().err
    assert loader.main(["--org", str(uuid.uuid4())]) == 2
    assert "organization not found" in capsys.readouterr().err
