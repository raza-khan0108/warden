"""C5: cached, job-built import graph with parent-folder labels, node cap and stale serving."""

import pytest
from sqlalchemy import select

from app.config import get_settings
from app.models import DiagramCache, Document
from app.services import diagram_cache
from app.services.diagram_graph import build_graph, disambiguate_labels, load_raw_graph
from app.services.symbol_graph import ensure_graph
from app.workers import tasks

SHA = "abc1234def"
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


@pytest.fixture
def world(db, make_user, make_org, add_member, make_repo):
    owner, member, outsider = make_user("o"), make_user("m"), make_user("x")
    org = make_org(owner)
    add_member(org, member)
    org_b = make_org(outsider)
    return dict(owner=owner, member=member, outsider=outsider, org=org, org_b=org_b,
                repo=make_repo(org), repo_b=make_repo(org_b, full_name="other/x"))


@pytest.fixture
def queued(monkeypatch):
    """Capture build task enqueues; call run() to execute them inline."""
    calls: list[tuple] = []
    monkeypatch.setattr(tasks.build_diagram_graph, "delay", lambda *a: calls.append(a))
    return calls


def index(db, org, repo, files, sha=SHA):
    for p, c in files.items():
        db.add(Document(org_id=org.id, repository_id=repo.id, source_type="code", path=p,
                        content_hash="h", content=c))
    repo.last_indexed_sha = sha
    db.commit()


def url(w, suffix="graph", repo="repo", org="org"):
    return f"/orgs/{w[org].id}/repos/{w[repo].id}/{suffix}"


def run(db, queued):
    while queued:
        org_id, repo_id, sha = queued.pop(0)
        tasks.build_diagram_graph(org_id, repo_id, sha)
    db.expire_all()


def test_first_request_builds_then_ready(db, world, client_for, queued):
    w = world
    index(db, w["org"], w["repo"], FILES)
    c = client_for(w["member"])
    b = c.get(url(w)).json()
    assert b["status"] == "building" and b["graph"] is None and b["stale"] is False
    assert b["sha"] == SHA and b["default_limit"] == 250 and b["max_limit"] == 1000
    assert len(queued) == 1
    assert c.get(url(w)).json()["status"] == "building" and len(queued) == 1  # no double enqueue
    run(db, queued)
    b = c.get(url(w)).json()
    assert b["status"] == "ready" and b["stale"] is False and b["graph_sha"] == SHA
    g = b["graph"]
    assert set(g) == {"sha", "truncated", "total_modules", "total_edges", "limit", "max_limit",
                      "can_show_more", "nodes", "edges", "folders"}
    assert g["truncated"] is False and g["total_modules"] == 7 and g["total_edges"] == 5
    assert g["can_show_more"] is False
    nodes = {n["id"]: n for n in g["nodes"]}
    assert [n["id"] for n in g["nodes"]] == sorted(nodes)
    a = nodes["app/api/a.py"]
    assert (a["out_degree"], a["in_degree"], a["label"], a["folder"]) == (2, 1, "a.py", "app/api")
    assert {d["name"] for d in a["definitions"]} >= {"handler", "K", "K.m"}
    assert {"source": "app/api/a.py", "target": "app/services/b.py"} in g["edges"]
    assert b == c.get(url(w)).json()  # deterministic, served from cache
    assert len(queued) == 0


def test_labels_use_parent_folders():
    assert disambiguate_labels(["pkg/__init__.py", "pkg/sub/__init__.py", "x.py"]) == {
        "pkg/__init__.py": "pkg/__init__.py", "pkg/sub/__init__.py": "sub/__init__.py",
        "x.py": "x.py"}
    assert disambiguate_labels(["a/x/i.ts", "b/x/i.ts", "c/j.ts"]) == {
        "a/x/i.ts": "a/x/i.ts", "b/x/i.ts": "b/x/i.ts", "c/j.ts": "j.ts"}
    assert disambiguate_labels(["a/index.ts", "a/b/index.ts", "index.ts"])["index.ts"] == "index.ts"


def test_labels_in_api(db, world, client_for, queued):
    w = world
    index(db, w["org"], w["repo"], FILES)
    c = client_for(w["owner"])
    c.get(url(w))
    run(db, queued)
    nodes = {n["id"]: n for n in c.get(url(w)).json()["graph"]["nodes"]}
    assert nodes["web/page.tsx"]["label"] == "web/page.tsx"
    assert nodes["lone/page.tsx"]["label"] == "lone/page.tsx"
    assert nodes["web/util.ts"]["label"] == "util.ts"


def test_limit_truncation_and_show_more(db, world, client_for, queued):
    w = world
    index(db, w["org"], w["repo"], {f"p/m{i:03d}.py": "x = 1\n" for i in range(300)})
    c = client_for(w["owner"])
    c.get(url(w))
    run(db, queued)
    g = c.get(url(w)).json()["graph"]
    assert len(g["nodes"]) == 250 and g["truncated"] is True and g["total_modules"] == 300
    assert g["limit"] == 250 and g["can_show_more"] is True
    g = c.get(url(w) + "?limit=10").json()["graph"]
    assert [n["id"] for n in g["nodes"]] == [f"p/m{i:03d}.py" for i in range(10)]  # ties by path
    g = c.get(url(w) + "?limit=400").json()["graph"]
    assert len(g["nodes"]) == 300 and g["truncated"] is False and g["can_show_more"] is False
    assert c.get(url(w) + "?limit=0").status_code == 422
    assert len(queued) == 0  # limits never rebuild


def test_limit_clamped_to_hard_max_and_setting(db, world, client_for, queued, monkeypatch):
    w = world
    index(db, w["org"], w["repo"], {f"p/m{i:03d}.py": "x = 1\n" for i in range(30)})
    monkeypatch.setenv("DIAGRAM_MAX_NODES", "5")
    monkeypatch.setenv("DIAGRAM_HARD_MAX_NODES", "12")
    get_settings.cache_clear()
    try:
        c = client_for(w["owner"])
        c.get(url(w))
        run(db, queued)
        b = c.get(url(w)).json()
        assert (b["default_limit"], b["max_limit"], len(b["graph"]["nodes"])) == (5, 12, 5)
        assert b["graph"]["can_show_more"] is True
        g = c.get(url(w) + "?limit=9999").json()["graph"]
        assert len(g["nodes"]) == 12 and g["truncated"] is True and g["can_show_more"] is False
    finally:
        monkeypatch.undo()
        get_settings.cache_clear()


def test_degree_ranking_keeps_connected(db, world):
    w = world
    index(db, w["org"], w["repo"], FILES)
    sha = ensure_graph(db, w["org"].id, w["repo"])
    g = build_graph(load_raw_graph(db, w["org"].id, w["repo"].id, sha), sha, cap=3)
    assert g["truncated"] is True and len(g["nodes"]) == 3
    keep = {n["id"] for n in g["nodes"]}
    assert all(e["source"] in keep and e["target"] in keep for e in g["edges"])


def test_stale_served_while_rebuilding(db, world, client_for, queued):
    w = world
    index(db, w["org"], w["repo"], FILES)
    c = client_for(w["owner"])
    c.get(url(w))
    run(db, queued)
    w["repo"].last_indexed_sha = "newsha999"
    db.commit()
    b = c.get(url(w)).json()
    assert b["status"] == "building" and b["stale"] is True and b["sha"] == "newsha999"
    assert b["graph_sha"] == SHA and b["graph"]["total_modules"] == 7
    assert len(queued) == 1
    run(db, queued)
    b = c.get(url(w)).json()
    assert b["status"] == "ready" and b["stale"] is False and b["graph_sha"] == "newsha999"
    rows = db.scalars(select(DiagramCache).where(DiagramCache.org_id == w["org"].id)).all()
    assert {r.commit_sha for r in rows} == {SHA, "newsha999"}


def test_failed_build_reports_and_retry(db, world, client_for, queued, monkeypatch):
    w = world
    index(db, w["org"], w["repo"], FILES)
    c = client_for(w["owner"])
    c.get(url(w))

    def boom(*a, **k):
        raise RuntimeError("secret internals")

    with monkeypatch.context() as m:
        m.setattr(diagram_cache, "ensure_graph", boom)
        run(db, queued)
    b = c.get(url(w)).json()
    assert b["status"] == "failed" and "RuntimeError" in b["error"]
    assert "secret internals" not in b["error"] and b["graph"] is None
    assert len(queued) == 0  # failure is not retried implicitly
    assert c.get(url(w) + "?retry=true").json()["status"] == "building"
    run(db, queued)
    assert c.get(url(w)).json()["status"] == "ready"


def test_stuck_building_restarts(db, world, client_for, queued):
    w = world
    index(db, w["org"], w["repo"], FILES)
    c = client_for(w["owner"])
    c.get(url(w))
    queued.clear()  # job lost (worker died)
    db.execute(DiagramCache.__table__.update().values(updated_at="2000-01-01T00:00:00+00:00"))
    db.commit()
    assert c.get(url(w)).json()["status"] == "building"
    assert len(queued) == 1
    run(db, queued)
    assert c.get(url(w)).json()["status"] == "ready"


def test_concurrent_stuck_reset_queues_once(db, world, client_for, queued):
    w = world
    index(db, w["org"], w["repo"], FILES)
    c = client_for(w["owner"])
    c.get(url(w))
    queued.clear()
    db.execute(DiagramCache.__table__.update().values(updated_at="2000-01-01T00:00:00+00:00"))
    db.commit()
    row = db.scalar(select(DiagramCache))
    diagram_cache._reset_and_build(db, w["org"].id, row)
    diagram_cache._reset_and_build(db, w["org"].id, row)  # second poller sees a fresh row
    assert len(queued) == 1


def test_reindex_during_build_is_superseded(db, world, queued):
    w = world
    index(db, w["org"], w["repo"], FILES)
    diagram_cache.get_status(db, w["org"].id, w["repo"])
    w["repo"].last_indexed_sha = "other"
    db.commit()
    org_id, repo_id, sha = queued.pop()
    assert tasks.build_diagram_graph(org_id, repo_id, sha) == {"status": "superseded"}
    assert db.scalars(select(DiagramCache)).all() == []


def test_broker_failure_marks_failed(db, world, client_for, monkeypatch):
    w = world
    index(db, w["org"], w["repo"], FILES)

    def down(*a):
        raise OSError("broker down")

    monkeypatch.setattr(tasks.build_diagram_graph, "delay", down)
    b = client_for(w["owner"]).get(url(w)).json()
    assert b["status"] == "failed" and "broker" not in (b["error"] or "")


def test_task_ignores_foreign_org(db, world, queued):
    w = world
    index(db, w["org"], w["repo"], FILES)
    diagram_cache.get_status(db, w["org"].id, w["repo"])
    _, repo_id, sha = queued.pop()
    assert tasks.build_diagram_graph(str(w["org_b"].id), repo_id, sha) == {"status": "missing"}
    assert db.scalar(select(DiagramCache.status)) == "building"


def test_errors_and_org_isolation(db, world, client_for, client, queued):
    w = world
    c = client_for(w["member"])
    r = c.get(url(w))
    assert r.status_code == 409 and "indexed" in r.json()["detail"]
    assert c.get(url(w, repo="repo_b")).status_code == 404
    assert client_for(w["outsider"]).get(url(w)).status_code == 403
    assert client.get(url(w)).status_code == 401
    index(db, w["org"], w["repo"], FILES)
    index(db, w["org_b"], w["repo_b"], {"secret/only_b.py": "x = 1\n"})
    c = client_for(w["owner"])
    c.get(url(w))
    client_for(w["outsider"]).get(url(w, repo="repo_b", org="org_b"))
    run(db, queued)
    ids = {n["id"] for n in c.get(url(w)).json()["graph"]["nodes"]}
    assert "secret/only_b.py" not in ids
    assert c.get(url(w, repo="repo_b")).status_code == 404
    assert client_for(w["outsider"]).get(url(w, repo="repo", org="org_b")).status_code == 404
    rows = db.scalars(select(DiagramCache)).all()
    assert {(r.org_id, r.repository_id) for r in rows} == {
        (w["org"].id, w["repo"].id), (w["org_b"].id, w["repo_b"].id)}
