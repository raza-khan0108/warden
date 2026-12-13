"""Interactive graph endpoint + AI overview endpoint. Offline: FakeLLM-style providers only."""

import logging

import pytest
from sqlalchemy import select

from app.config import get_settings
from app.models import AgentRun, Document, LLMCache
from app.services import diagram_overview as ov
from app.services import llm_store
from app.services.diagram_graph import build_graph, disambiguate_labels, load_raw_graph
from app.services.llm import FakeLLM, LLMError, ProviderSpec

SHA = "abc1234def"
GOOD = (
    'flowchart TD\n  A["API layer"]\n  B["Services"]\n  C["Database"]\n'
    "  A -->|calls| B\n  B --> C"
)


@pytest.fixture(autouse=True)
def _loggers_enabled():
    for n in ("app.services.diagram_overview", "app.services.llm_router"):
        logging.getLogger(n).disabled = False


@pytest.fixture
def world(db, make_user, make_org, add_member, make_repo):
    owner, member, outsider = make_user("o"), make_user("m"), make_user("x")
    org = make_org(owner)
    add_member(org, member)
    org_b = make_org(outsider)
    return dict(
        owner=owner, member=member, outsider=outsider, org=org, org_b=org_b,
        repo=make_repo(org), repo_b=make_repo(org_b, full_name="other/x"),
    )


def index(db, org, repo, files):
    for p, c in files.items():
        db.add(Document(org_id=org.id, repository_id=repo.id, source_type="code", path=p,
                        content_hash="h", content=c))
    repo.last_indexed_sha = SHA
    db.commit()


FILES = {
    "app/api/a.py": "from app.services import b\nfrom app.services import c\n\n"
    "def handler():\n    pass\n\nclass K:\n    def m(self):\n        pass\n",
    "app/services/b.py": "import os\nfrom app.services import c\n",
    "app/services/c.py": "X = 1\n",
    "web/page.tsx": "import x from './util'\nexport function Page() { return 1 }\n",
    "web/util.ts": "export const x = 1\n",
    "lone/page.tsx": "export const y = 2\n",
    "setup.py": "import app.api.a\n",
}


# ------------------------------------------------------------------------------ /graph


def url(w, suffix, repo="repo", org="org"):
    return f"/orgs/{w[org].id}/repos/{w[repo].id}/{suffix}"


def test_graph_shape_and_ordering(db, world, client_for):
    w = world
    index(db, w["org"], w["repo"], FILES)
    r = client_for(w["member"]).get(url(w, "graph"))
    assert r.status_code == 200
    b = r.json()
    assert set(b) == {"sha", "truncated", "total_modules", "total_edges", "nodes", "edges",
                      "folders"}
    assert b["sha"] == SHA and b["truncated"] is False and b["total_modules"] == 7
    assert b["total_edges"] == len(b["edges"]) == 5
    ids = [n["id"] for n in b["nodes"]]
    assert ids == sorted(ids)
    nodes = {n["id"]: n for n in b["nodes"]}
    assert set(nodes["app/api/a.py"]) == {"id", "path", "label", "folder", "language", "in_degree",
                                          "out_degree", "definitions"}
    a = nodes["app/api/a.py"]
    assert a["folder"] == "app/api" and a["language"] == "python" and a["label"] == "a.py"
    assert (a["out_degree"], a["in_degree"]) == (2, 1)
    names = [d["name"] for d in a["definitions"]]
    assert "handler" in names and "K" in names and "K.m" in names
    assert names.index("K.m") == len(names) - 1  # nested after top-level
    assert set(a["definitions"][0]) == {"name", "kind", "start_line", "end_line"}
    assert nodes["setup.py"]["folder"] == ""
    assert nodes["web/page.tsx"]["language"] == "tsx"
    assert nodes["web/util.ts"]["language"] == "typescript"
    for e in b["edges"]:
        assert e["source"] in nodes and e["target"] in nodes and e["source"] != e["target"]
    assert {"source": "app/api/a.py", "target": "app/services/b.py"} in b["edges"]
    f = {x["id"]: x for x in b["folders"]}
    assert f[""] == {"id": "", "label": "(root)", "count": 1}
    assert f["app/services"]["count"] == 2
    assert r.json() == client_for(w["owner"]).get(url(w, "graph")).json()  # deterministic


def test_graph_label_disambiguation(db, world, client_for):
    w = world
    index(db, w["org"], w["repo"], FILES)
    nodes = {n["id"]: n for n in client_for(w["owner"]).get(url(w, "graph")).json()["nodes"]}
    assert nodes["web/page.tsx"]["label"] == "web/page.tsx"
    assert nodes["lone/page.tsx"]["label"] == "lone/page.tsx"
    assert nodes["web/util.ts"]["label"] == "util.ts"
    assert disambiguate_labels(["a/x/i.ts", "b/x/i.ts", "c/j.ts"]) == {
        "a/x/i.ts": "a/x/i.ts", "b/x/i.ts": "b/x/i.ts", "c/j.ts": "j.ts"}


def test_graph_cap_and_truncated(db, world):
    w = world
    index(db, w["org"], w["repo"], {f"p/m{i:03d}.py": "x = 1\n" for i in range(300)})
    from app.services.symbol_graph import ensure_graph

    sha = ensure_graph(db, w["org"].id, w["repo"])
    g = build_graph(load_raw_graph(db, w["org"].id, w["repo"].id, sha), sha)
    assert g["truncated"] is True and g["total_modules"] == 300 and len(g["nodes"]) == 250
    assert [n["id"] for n in g["nodes"]] == sorted(n["id"] for n in g["nodes"])
    small = build_graph(load_raw_graph(db, w["org"].id, w["repo"].id, sha), sha, cap=10)
    assert [n["id"] for n in small["nodes"]] == [f"p/m{i:03d}.py" for i in range(10)]  # path ties


def test_graph_degree_ranking_keeps_connected(db, world):
    w = world
    index(db, w["org"], w["repo"], FILES)
    from app.services.symbol_graph import ensure_graph

    sha = ensure_graph(db, w["org"].id, w["repo"])
    g = build_graph(load_raw_graph(db, w["org"].id, w["repo"].id, sha), sha, cap=3)
    assert g["truncated"] is True and len(g["nodes"]) == 3
    keep = {n["id"] for n in g["nodes"]}
    assert all(e["source"] in keep and e["target"] in keep for e in g["edges"])


def test_graph_404_409_403_401(db, world, client_for, client):
    w = world
    c = client_for(w["member"])
    r = c.get(url(w, "graph"))
    assert r.status_code == 409 and "indexed" in r.json()["detail"]
    assert c.get(url(w, "graph", repo="repo_b")).status_code == 404  # other org's repo
    assert client_for(w["outsider"]).get(url(w, "graph")).status_code == 403
    assert client.get(url(w, "graph")).status_code == 401


def test_graph_org_isolation(db, world, client_for):
    w = world
    index(db, w["org"], w["repo"], FILES)
    index(db, w["org_b"], w["repo_b"], {"secret/only_b.py": "x = 1\n"})
    ids = {n["id"] for n in client_for(w["owner"]).get(url(w, "graph")).json()["nodes"]}
    assert "secret/only_b.py" not in ids
    r = client_for(w["owner"]).get(url(w, "graph", repo="repo_b"))
    assert r.status_code == 404
    r = client_for(w["outsider"]).get(url(w, "graph", repo="repo", org="org_b"))
    assert r.status_code == 404


# ---------------------------------------------------------------------------- validator


@pytest.mark.parametrize("bad", [
    GOOD + '\n  click A href "javascript:alert(1)"',
    'flowchart TD\n  A["<script>alert(1)</script>"]',
    'flowchart TD\n%%{init: {"securityLevel":"loose"}}%%\n  A["x"]',
    'flowchart TD\n  A["x"]\n  style A fill:#f00',
    'flowchart TD\n  A["x"]\n  classDef a fill:#f00',
    'flowchart TD\n  A["x"]\n  linkStyle 0 stroke:red',
    'flowchart TD\n  A["x"]\n  A --> B',
    'flowchart TD\n  A["x"]; click A call f()',
    'graph TD\n  A["x"]',
    'flowchart TD\n  subgraph s\n  A["x"]\n  end',
    'flowchart TD\n  A["a\\"]\n',
    'flowchart TD\n  A["x"]\n  A -->|<b>| A',
    "flowchart TD\n" + "\n".join(f'  N{i}["x"]' for i in range(15)),
    'flowchart TD\n  A["' + "a" * 5000 + '"]',
    'flowchart TD\n  A["x"]\n  B["javascript:alert(1)"]',
])
def test_validate_overview_rejects(bad):
    assert ov.validate_overview(bad)
    assert ov.parse_model_output(bad) is None


def test_validate_overview_accepts_and_strips_fences():
    assert ov.validate_overview(GOOD) == []
    assert ov.parse_model_output("```mermaid\n" + GOOD + "\n```") == GOOD
    assert ov.parse_model_output("Sure! here:\n" + GOOD) is None
    assert ov.validate_overview(GOOD.replace("TD", "LR")) == []


# ---------------------------------------------------------------------------- /overview


class Provider(FakeLLM):
    """Offline provider with a configurable data policy."""

    def __init__(self, responses=None, policy="public_only", name="groq"):
        super().__init__(responses=responses or [])
        self._spec = ProviderSpec(name, name + "-m", policy)

    @property
    def spec(self):
        return self._spec


@pytest.fixture
def use_llm(monkeypatch):
    def _use(*providers):
        from app.services.llm_limits import LimitManager
        from app.services.llm_router import LLMRouter

        r = LLMRouter(list(providers), limits=LimitManager())
        monkeypatch.setattr(ov, "get_llm", lambda: r)
        return r

    return _use


def public(db, repo):
    repo.is_private = False
    db.commit()


def post(c, w, repo="repo"):
    return c.post(url(w, "diagram/overview", repo=repo))


def test_overview_ok_and_run_recorded(db, world, client_for, use_llm, caplog):
    w = world
    index(db, w["org"], w["repo"], FILES)
    public(db, w["repo"])
    p = Provider([GOOD])
    use_llm(p)
    with caplog.at_level(logging.DEBUG):
        r = post(client_for(w["member"]), w)
    assert r.status_code == 200
    b = r.json()
    assert set(b) == {"mermaid", "source", "provider", "model", "cached", "sha", "message"}
    assert b["mermaid"] == GOOD and b["source"] == "ai" and b["cached"] is False
    assert (b["provider"], b["model"], b["sha"], b["message"]) == ("groq", "groq-m", SHA, None)
    sent = p.calls[0]
    assert "untrusted" in sent.system and "app/api/a.py" in sent.messages[0]["content"]
    assert ov.estimate_tokens(sent.messages[0]["content"]) < 2500
    run = db.scalars(select(AgentRun).where(AgentRun.org_id == w["org"].id)).one()
    assert (run.agent_name, run.status) == ("diagram_overview", "completed")
    assert run.tokens and run.output["source"] == "ai" and run.repository_id == w["repo"].id
    assert not db.scalars(select(AgentRun).where(AgentRun.org_id == w["org_b"].id)).all()
    assert llm_store.usage_today(db, w["org"].id) > 0
    for rec in caplog.records:  # no prompt text, paths or model text in logs
        msg = rec.getMessage()
        assert "app/api/a.py" not in msg and "API layer" not in msg and "handler" not in msg


def test_overview_cache_hit_second_call(db, world, client_for, use_llm):
    w = world
    index(db, w["org"], w["repo"], FILES)
    public(db, w["repo"])
    p = Provider([GOOD])
    use_llm(p)
    c = client_for(w["owner"])
    assert post(c, w).json()["cached"] is False
    used = llm_store.usage_today(db, w["org"].id)
    r2 = post(c, w).json()
    assert r2["cached"] is True and r2["source"] == "ai" and r2["mermaid"] == GOOD
    assert r2["provider"] == "groq"
    assert len(p.calls) == 1 and llm_store.usage_today(db, w["org"].id) == used
    assert db.scalars(select(LLMCache).where(LLMCache.org_id == w["org"].id)).all()
    assert not db.scalars(select(LLMCache).where(LLMCache.org_id == w["org_b"].id)).all()


def test_overview_invalid_then_retry_ok(db, world, client_for, use_llm):
    w = world
    index(db, w["org"], w["repo"], FILES)
    public(db, w["repo"])
    p = Provider(["I think the repo is nice", "```mermaid\n" + GOOD + "\n```"])
    use_llm(p)
    b = post(client_for(w["owner"]), w).json()
    assert b["source"] == "ai" and b["mermaid"] == GOOD and len(p.calls) == 2
    assert "not valid" in p.calls[1].messages[-1]["content"]


@pytest.mark.parametrize("evil", [
    GOOD + '\n  click A href "javascript:alert(1)"',
    'flowchart TD\n  A["<script>alert(1)</script>"]',
    'flowchart TD\n%%{init: {"securityLevel":"loose"}}%%\n  A["x"]',
])
def test_overview_injection_falls_back(db, world, client_for, use_llm, evil):
    w = world
    index(db, w["org"], w["repo"], FILES)
    public(db, w["repo"])
    p = Provider([evil, evil])
    use_llm(p)
    r = post(client_for(w["owner"]), w)
    assert r.status_code == 200
    b = r.json()
    assert b["source"] == "fallback" and b["message"] and len(p.calls) == 2
    for bad in ("click", "<script", "%%", "javascript"):
        assert bad not in b["mermaid"]
    assert ov.validate_overview(b["mermaid"]) == []
    assert 'F1["' in b["mermaid"] and "files" in b["mermaid"]
    assert not db.scalars(select(LLMCache).where(LLMCache.org_id == w["org"].id)).all()
    run = db.scalars(select(AgentRun).where(AgentRun.org_id == w["org"].id)).one()
    assert run.output["source"] == "fallback"


def test_fallback_aggregates_folder_edges(db, world):
    w = world
    index(db, w["org"], w["repo"], FILES)
    from app.services.symbol_graph import ensure_graph

    sha = ensure_graph(db, w["org"].id, w["repo"])
    m = ov.fallback_mermaid(load_raw_graph(db, w["org"].id, w["repo"].id, sha))
    assert ov.validate_overview(m) == [] and "-->" in m and m.startswith("flowchart TD")


def test_overview_private_repo_refused_provider_never_called(db, world, client_for, use_llm):
    w = world
    index(db, w["org"], w["repo"], FILES)  # make_repo default: private
    g = Provider([GOOD])
    use_llm(g)
    r = post(client_for(w["owner"]), w)
    assert r.status_code == 409 and "Ollama" in r.json()["detail"]
    assert g.calls == []
    run = db.scalars(select(AgentRun).where(AgentRun.org_id == w["org"].id)).one()
    assert run.status == "failed"


def test_overview_private_repo_uses_local_provider(db, world, client_for, use_llm):
    w = world
    index(db, w["org"], w["repo"], FILES)
    groq, local = Provider([GOOD]), Provider([GOOD], policy="local", name="ollama")
    use_llm(groq, local)
    b = post(client_for(w["owner"]), w).json()
    assert b["provider"] == "ollama" and groq.calls == [] and len(local.calls) == 1


def test_overview_other_error_kinds(db, world, client_for, use_llm):
    w = world
    index(db, w["org"], w["repo"], FILES)
    public(db, w["repo"])
    SECRET = "gsk_SECRET provider text"
    c = client_for(w["owner"])
    use_llm(Provider([LLMError(SECRET, "rate_limit")]))
    r = post(c, w)
    assert r.status_code == 503 and "gsk_" not in r.text
    use_llm(Provider([LLMError(SECRET, "server")]))
    r = post(c, w)
    assert r.status_code == 502 and "gsk_" not in r.text


def test_overview_budget_exceeded_429_but_cache_served(db, world, client_for, use_llm, monkeypatch):
    w = world
    index(db, w["org"], w["repo"], FILES)
    public(db, w["repo"])
    p = Provider([GOOD])
    use_llm(p)
    c = client_for(w["owner"])
    assert post(c, w).status_code == 200
    monkeypatch.setenv("ORG_DAILY_TOKEN_BUDGET", "5")
    get_settings.cache_clear()
    try:
        assert post(c, w).json()["cached"] is True  # cache costs nothing
        db.query(LLMCache).delete()
        db.commit()
        r = post(c, w)
        assert r.status_code == 429 and r.json()["detail"].startswith("token_budget_exceeded")
        assert len(p.calls) == 1
    finally:
        monkeypatch.undo()
        get_settings.cache_clear()


def test_overview_404_409_403_and_isolation(db, world, client_for, use_llm):
    w = world
    p = Provider([GOOD])
    use_llm(p)
    c = client_for(w["member"])
    assert post(c, w).status_code == 409
    assert post(c, w, repo="repo_b").status_code == 404
    assert client_for(w["outsider"]).post(url(w, "diagram/overview")).status_code == 403
    assert p.calls == []
