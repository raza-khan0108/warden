"""Eval retrieval script: cases file, matching logic, end-to-end output. Offline."""

import uuid
from pathlib import Path

import pytest

from app.evals import retrieval as ev
from app.models import Chunk, Document
from app.services.embeddings import FakeEmbedder
from app.services.search import SearchHit

EMB = FakeEmbedder()
REPO_ROOT = Path(__file__).resolve().parents[2]


def hit(path="a.py", symbol=None, s=1, e=10):
    u = uuid.uuid4()
    return SearchHit(u, u, u, "acme/app", path, None, s, e, symbol, "x", "code", 0.1, 1, 1, 0.0)


def test_cases_file_valid():
    cases = ev.load_cases()
    assert len(cases) >= 18
    assert len({c["id"] for c in cases}) == len(cases)
    for c in cases:
        assert (REPO_ROOT / c["expected_path"]).is_file(), c["expected_path"]
        if c.get("expected_symbol"):
            leaf = c["expected_symbol"].split(".")[-1]
            assert leaf in (REPO_ROOT / c["expected_path"]).read_text(encoding="utf-8")


def test_load_errors(tmp_path):
    with pytest.raises(ev.CasesError, match="not found"):
        ev.load_cases(tmp_path / "nope.jsonl")
    p = tmp_path / "c.jsonl"
    p.write_text('{"id":"a","question":"q","expected_path":"x"}\n' * 2)
    with pytest.raises(ev.CasesError, match="duplicate"):
        ev.load_cases(p)
    p.write_text('{"id":"a","question":"q"}\n')
    with pytest.raises(ev.CasesError, match="expected_path"):
        ev.load_cases(p)


def test_matching():
    c = {"expected_path": "a.py"}
    assert ev.matches(c, hit("a.py"))
    assert not ev.matches(c, hit("b.py"))
    cs = {"expected_path": "a.py", "expected_symbol": "f"}
    assert ev.matches(cs, hit("a.py", "f"))
    assert not ev.matches(cs, hit("a.py", "g"))
    assert not ev.matches(cs, hit("a.py", None))
    cl = {"expected_path": "a.py", "line_range": [20, 30]}
    assert ev.matches(cl, hit("a.py", s=25, e=40))
    assert ev.matches(cl, hit("a.py", s=30, e=31))
    assert not ev.matches(cl, hit("a.py", s=1, e=19))
    assert not ev.matches(cl, hit("a.py", s=31, e=40))
    assert ev.first_hit_rank(c, [hit("x"), hit("a.py")]) == 2
    assert ev.first_hit_rank(c, [hit("x")]) is None


def test_end_to_end(db, make_user, make_org, make_repo, tmp_path, capsys):
    org = make_org(make_user())
    repo = make_repo(org)
    other = make_org(make_user("other@example.com"))
    other_repo = make_repo(other)
    for o, r, path, body, sym in [
        (org, repo, "svc/auth.py", "verify webhook signature hmac", "verify"),
        (org, repo, "svc/other.py", "completely different banana", "banana"),
        (other, other_repo, "svc/secret.py", "verify webhook signature hmac", "verify"),
    ]:
        d = Document(
            org_id=o.id,
            repository_id=r.id,
            source_type="code",
            path=path,
            content_hash=uuid.uuid4().hex,
        )
        db.add(d)
        db.flush()
        db.add(
            Chunk(
                org_id=o.id,
                document_id=d.id,
                text=body,
                symbol=sym,
                start_line=1,
                end_line=5,
                embedding=EMB.embed([body])[0],
                embedding_model=EMB.name,
            )
        )
    db.commit()
    cases = [
        {
            "id": "c1",
            "question": "verify webhook signature hmac",
            "expected_path": "svc/auth.py",
            "expected_symbol": "verify",
        },
        {"id": "c2", "question": "banana", "expected_path": "svc/missing.py"},
    ]
    rep = ev.run(db, org.id, cases, k=5, embedder=EMB)
    assert (rep["hits"], rep["n"]) == (1, 2)
    assert rep["results"][0]["rank"] == 1
    assert rep["results"][1]["top1_path"] == "svc/other.py"  # tenancy: never svc/secret.py
    assert rep["mrr"] == pytest.approx(0.5)
    out = ev.format_report(rep)
    assert "retrieval hit rate @5: 1/2 = 50.0%" in out
    assert "HIT" in out and "MISS" in out
    assert "banana" not in out.replace("svc/other.py", "")  # no chunk text


def test_main_errors(capsys):
    assert ev.main(["--org", str(uuid.uuid4()), "--cases", "/no/such.jsonl"]) == 2
    assert "not found" in capsys.readouterr().err
