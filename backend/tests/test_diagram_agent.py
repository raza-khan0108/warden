import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.agents import diagram as dg
from app.api.diagram import router
from app.db import get_db
from app.models import AgentRun, Document
from app.services.sessions import COOKIE_NAME, create_session_token

GOOD = 'flowchart LR\n  subgraph c1["app/api"]\n    n1["a.py"]\n    n2["b.py"]\n  end\n  n1 --> n2'


def test_validator_accepts_good():
    assert dg.validate_mermaid(GOOD) == []


@pytest.mark.parametrize(
    "bad",
    [
        'flowchart LR\n  n1["x"]\n  n1 --> n9',
        'graph LR\n  n1["x"]',
        'flowchart LR\n  n1["x"]\n  click n1 href "javascript:alert(1)"',
        'flowchart LR\n  n1["x"]\n%%{init: {"securityLevel":"loose"}}%%',
        'flowchart LR\n  n1["x"]; click n1 call f()',
        'flowchart LR\n  n1["<b>x</b>"]',
        'flowchart LR\n  n1["x"] --> n1',
        'flowchart LR\n  subgraph c1["a"]\n    n1["x"]',
    ],
)
def test_validator_rejects(bad):
    assert dg.validate_mermaid(bad)


def test_validator_size_caps():
    many = "flowchart LR\n" + "\n".join(f'  n{i}["x"]' for i in range(1, 62))
    assert any("too many nodes" in e for e in dg.validate_mermaid(many))
    big = 'flowchart LR\n  n1["' + "a" * 9000 + '"]'
    assert any("bytes" in e for e in dg.validate_mermaid(big))


def test_sanitize_injection_labels():
    evil = '"]; click n1 href "javascript:alert(1)" %%{init: x} <img onerror=1> `x` [y]\nz'
    out = dg.sanitize_label(evil)
    for ch in '"[];<>`\n%':
        assert ch not in out
    for w in ("javascript:", "href", "%%"):
        assert w not in out.lower()
    mer = dg.render_mermaid(['a/"]; click n1 href "javascript:x".py', "a/b.py"], [])
    assert dg.validate_mermaid(mer) == []


def test_render_injection_label_is_valid_and_inert():
    mer = dg.render_mermaid(['x/"]; click n1 href "javascript:a".py', "x/b.py"], [])
    assert dg.validate_mermaid(mer) == []
    assert "href" not in mer and "javascript" not in mer


def _chain(n):
    mods = [f"pkg/m{i:03d}.py" for i in range(n)]
    return mods, [(mods[i], mods[i + 1]) for i in range(n - 1)]


def test_deterministic_and_cap():
    mods, edges = _chain(100)
    r1 = dg.generate_diagram(lambda: (mods, edges))
    r2 = dg.generate_diagram(lambda: (list(reversed(mods)), list(reversed(edges))))
    assert r1.mermaid == r2.mermaid
    assert r1.nodes == 40 and r1.truncated
    assert dg.validate_mermaid(r1.mermaid) == []


def test_empty_graph_message():
    r = dg.generate_diagram(lambda: (["a.py"], []))
    assert r.mermaid == "" and r.nodes == 0 and r.message


def test_fallback_uses_smaller_cap(monkeypatch):
    mods, edges = _chain(60)
    real = dg.validate_mermaid
    monkeypatch.setattr(
        dg, "validate_mermaid", lambda t: ["boom"] if t.count('["') > 25 else real(t)
    )
    r = dg.generate_diagram(lambda: (mods, edges))
    assert r.nodes == 20 and r.mermaid


def test_fallback_exhausted_returns_empty_with_message(monkeypatch):
    mods, edges = _chain(10)
    monkeypatch.setattr(dg, "validate_mermaid", lambda t: ["always bad"])
    r = dg.generate_diagram(lambda: (mods, edges))
    assert r.mermaid == "" and r.nodes == 0 and "validation failed" in r.message


# ------------------------------------------------------------------ API + runs


@pytest.fixture
def world(db, make_user, make_org, add_member, make_repo):
    owner, member, outsider = make_user("o"), make_user("m"), make_user("x")
    org = make_org(owner)
    add_member(org, member)
    org_b = make_org(outsider)
    repo = make_repo(org)
    repo_b = make_repo(org_b, full_name="other/x")

    app = FastAPI()
    app.include_router(router)

    def _db():
        from app.db import SessionLocal

        s = SessionLocal()
        try:
            yield s
        finally:
            s.close()

    app.dependency_overrides[get_db] = _db

    def client(user):
        c = TestClient(app)
        c.cookies.set(COOKIE_NAME, create_session_token(user.id))
        return c

    return dict(
        owner=owner,
        member=member,
        outsider=outsider,
        org=org,
        org_b=org_b,
        repo=repo,
        repo_b=repo_b,
        client=client,
    )


def _index(db, org, repo):
    files = {"app/api/a.py": "from app.services import b\n", "app/services/b.py": "import os\n"}
    for p, c in files.items():
        db.add(
            Document(
                org_id=org.id,
                repository_id=repo.id,
                source_type="code",
                path=p,
                content_hash="h",
                content=c,
            )
        )
    repo.last_indexed_sha = "abc1234def"
    db.commit()


def test_api_404_409_200_403(db, world):
    w = world
    url = f"/orgs/{w['org'].id}/repos/{w['repo'].id}/diagram"
    c = w["client"](w["member"])
    assert c.get(url).status_code == 409
    assert "indexed" in c.get(url).json()["detail"]
    assert c.get(f"/orgs/{w['org'].id}/repos/{w['repo_b'].id}/diagram").status_code == 404
    assert w["client"](w["outsider"]).get(url).status_code == 403
    _index(db, w["org"], w["repo"])
    r = c.get(url)
    assert r.status_code == 200
    body = r.json()
    assert set(body) == {"mermaid", "nodes", "edges", "truncated", "sha", "run_id", "message"}
    assert body["nodes"] == 2 and body["edges"] == 1 and body["sha"] == "abc1234def"
    assert body["mermaid"].startswith("flowchart LR")
    assert dg.validate_mermaid(body["mermaid"]) == []
    assert c.get(url).json()["mermaid"] == body["mermaid"]


def test_agent_run_recorded(db, world):
    w = world
    _index(db, w["org"], w["repo"])
    w["client"](w["owner"]).get(f"/orgs/{w['org'].id}/repos/{w['repo'].id}/diagram")
    db.expire_all()
    runs = db.scalars(select(AgentRun).where(AgentRun.org_id == w["org"].id)).all()
    assert len(runs) == 1
    r = runs[0]
    assert (r.agent_name, r.trigger, r.status) == ("diagram", "api", "completed")
    assert r.input == {"repository_id": str(w["repo"].id), "sha": "abc1234def"}
    assert r.output == {"nodes": 2, "edges": 1, "truncated": False}
    assert r.trace_id and r.finished_at and r.started_at
    assert not db.scalars(select(AgentRun).where(AgentRun.org_id == w["org_b"].id)).all()


def test_agent_run_failed(db, world, monkeypatch):
    w = world
    _index(db, w["org"], w["repo"])
    monkeypatch.setattr(
        dg, "ensure_graph", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("x"))
    )
    c = w["client"](w["owner"])
    with pytest.raises(RuntimeError):
        c.get(f"/orgs/{w['org'].id}/repos/{w['repo'].id}/diagram")
    db.expire_all()
    r = db.scalars(select(AgentRun).where(AgentRun.org_id == w["org"].id)).one()
    assert r.status == "failed" and r.finished_at
