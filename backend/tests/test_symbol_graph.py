import pytest
from sqlalchemy import select

from app.models import Document, SymbolGraph
from app.services.symbol_graph import NotIndexedError, build_rows, ensure_graph

PY_FILES = {
    "app/__init__.py": "",
    "app/api/__init__.py": "",
    "app/api/users.py": (
        "import os\nimport requests.adapters\nfrom app.services import users as svc\n"
        "from ..models import User\nfrom . import helpers\n\n"
        "class Router:\n    def get(self):\n        pass\n\n"
        "def handler():\n    return 1\n"
    ),
    "app/api/helpers.py": "def h(): pass\n",
    "app/services/users.py": "from app.models import User\n",
    "app/models.py": "class User: pass\n",
}
TS_FILES = {
    "web/src/a.ts": (
        "import { b } from './b';\nimport c from './lib';\nimport React from 'react';\n"
        "import x from '@scope/pkg/deep';\nexport const f = () => 1;\n"
        "export function g() {}\nexport class K { m() {} }\ninterface I {}\n"
    ),
    "web/src/b.tsx": "export const B = () => null;\n",
    "web/src/lib/index.ts": "export const z = 1;\n",
    "README.go": "package main\n",
}


def _imports(rows, path):
    return [
        (r.name, r.target, r.meta.get("internal"))
        for r in rows
        if r.path == path and r.kind == "import"
    ]


def test_python_extraction():
    rows = build_rows(PY_FILES)
    imps = _imports(rows, "app/api/users.py")
    assert ("os", "os", False) in imps
    assert ("requests.adapters", "requests", False) in imps
    assert ("app.services", "app/services/users.py", True) in imps
    assert ("..models", "app/models.py", True) in imps
    assert (".", "app/api/helpers.py", True) in imps
    defs = {
        (r.name, r.start_line, r.end_line)
        for r in rows
        if r.path == "app/api/users.py" and r.kind == "definition"
    }
    assert ("Router", 7, 9) in defs and ("Router.get", 8, 9) in defs and ("handler", 11, 12) in defs
    assert sum(1 for r in rows if r.kind == "module") == len(PY_FILES)


def test_ts_extraction_and_other_langs():
    rows = build_rows(TS_FILES)
    imps = _imports(rows, "web/src/a.ts")
    assert ("./b", "web/src/b.tsx", True) in imps
    assert ("./lib", "web/src/lib/index.ts", True) in imps
    assert ("react", "react", False) in imps or ("react", "react", False) == imps[2]
    assert ("@scope/pkg/deep", "@scope/pkg", False) in imps
    names = {r.name for r in rows if r.path == "web/src/a.ts" and r.kind == "definition"}
    assert {"f", "g", "K", "K.m", "I"} <= names
    go = [r for r in rows if r.path == "README.go"]
    assert [r.kind for r in go] == ["module"]


def test_bad_and_huge_files_do_not_crash():
    rows = build_rows({"a.py": "def (:\n  ((", "b.py": "x = 1\n" * 100000})
    assert {r.path for r in rows if r.kind == "module"} == {"a.py", "b.py"}
    assert [r.kind for r in rows if r.path == "b.py"] == ["module"]


def _seed(db, org, repo, files, sha):
    db.query(Document).filter(Document.repository_id == repo.id).delete()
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
    repo.last_indexed_sha = sha
    db.commit()


def _rows(db, org, repo):
    return db.scalars(
        select(SymbolGraph).where(
            SymbolGraph.org_id == org.id, SymbolGraph.repository_id == repo.id
        )
    ).all()


def test_rebuild_on_sha_change_and_isolation(db, make_user, make_org, make_repo):
    u1, u2 = make_user(), make_user()
    o1, o2 = make_org(u1), make_org(u2)
    r1, r2 = make_repo(o1), make_repo(o2)
    _seed(db, o1, r1, {"a.py": "import b\n", "b.py": "x=1\n"}, "sha1")
    _seed(db, o2, r2, {"a.py": "import b\n", "b.py": "x=1\n", "c.py": "y=1\n"}, "shaX")
    assert ensure_graph(db, o1.id, r1) == "sha1"
    assert ensure_graph(db, o2.id, r2) == "shaX"
    n1 = len(_rows(db, o1, r1))
    assert {r.commit_sha for r in _rows(db, o1, r1)} == {"sha1"}
    assert {r.org_id for r in _rows(db, o2, r2)} == {o2.id}
    # unchanged sha: no rebuild (ids stable)
    ids = {r.id for r in _rows(db, o1, r1)}
    ensure_graph(db, o1.id, r1)
    assert {r.id for r in _rows(db, o1, r1)} == ids
    # sha change: rebuilt, other org untouched
    _seed(db, o1, r1, {"a.py": "import b\n", "b.py": "x=1\n", "z.py": "q=1\n"}, "sha2")
    ensure_graph(db, o1.id, r1)
    rows = _rows(db, o1, r1)
    assert {r.commit_sha for r in rows} == {"sha2"} and len(rows) > n1
    assert {r.commit_sha for r in _rows(db, o2, r2)} == {"shaX"}


def test_not_indexed(db, make_user, make_org, make_repo):
    u = make_user()
    o = make_org(u)
    r = make_repo(o)
    with pytest.raises(NotIndexedError):
        ensure_graph(db, o.id, r)
