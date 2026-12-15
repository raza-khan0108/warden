"""AST guard: GitHub write HTTP calls and the write path live only inside the MCP gateway.

Walks every app/**/*.py with `ast` (no regex over source): comments/docstrings never trigger it
and aliasing/evasion is resolved: `from httpx import post as p`, `import httpx as h`,
`p = client.post`, `getattr(x, "po" + "st")`, f-strings, string-built URLs,
`__import__("requests")`.

Known limits (documented, not hidden): a verb built from runtime data (not constant-foldable) and
`stream`/`send` references that are not called are not detected; the layered defence is that the
only code holding a write-scoped token is the gateway's execute_approved."""
from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

APP = Path(__file__).resolve().parent.parent / "app"

# Files that may make outbound POST-style calls, with the reason. Everything else is flagged.
HTTP_ALLOW = {
    "services/github_app.py": "installation token exchange + read-only GraphQL blame query",
    "services/github_oauth.py": "OAuth code exchange (not a GitHub repo write)",
    "services/llm_providers.py": "LLM provider streaming POST (not GitHub)",
    "mcp/github_tools.py": "the ONLY GitHub repo write HTTP call (HttpGitHubWriter)",
    "mcp/token_mint.py": "scoped installation-token mint (writes nothing to any repo)",
}
# Explicit allow-list inside app/mcp/: a new file there that calls a write verb is NOT allowed.
MCP_HTTP_ALLOW = {"mcp/github_tools.py", "mcp/token_mint.py"}
# Files whose string literals may hold GitHub REST paths (github_app has the READ paths).
LITERAL_ALLOW = {"services/github_app.py"}

# name -> files allowed to reference it
NAME_ALLOW = {
    "execute_approved": {"mcp/gateway.py", "services/approvals.py"},
    "mint_installation_token": {"mcp/gateway.py", "mcp/token_mint.py"},
    "GitHubWriter": {"mcp/github_tools.py"},
    "HttpGitHubWriter": {"mcp/github_tools.py"},
    "FakeGitHubWriter": {"mcp/github_tools.py"},
    "get_github_writer": {"mcp/github_tools.py"},
    "run_write": {"mcp/github_tools.py", "mcp/gateway.py"},
    "post_pr_comment": {"mcp/github_tools.py", "mcp/tools.py", "mcp/gateway.py"},
    "create_issue": {"mcp/github_tools.py", "mcp/tools.py", "mcp/gateway.py"},
}

WRITE_VERBS = {"post", "put", "patch", "delete"}
CALL_VERBS = {"request", "send", "urlopen"}
HTTP_METHOD_STRINGS = {"POST", "PUT", "PATCH", "DELETE"}
HTTP_MODULES = {"httpx", "requests", "urllib.request", "http.client", "aiohttp", "urllib3"}
BANNED_IMPORTS = {"requests", "urllib.request", "http.client", "aiohttp", "urllib3"}

GITHUB_WRITE_PATH = re.compile(
    r"(api\.github\.com|/repos/)\S*?/(issues|pulls|comments|merge|reviews|git/refs|releases|"
    r"check-runs|statuses|dispatches)\b"
)
MUTATION = re.compile(r"(?i)\bmutation\b")


# ------------------------------------------------------------------ folding helpers

def _consts(tree: ast.AST) -> dict[str, str]:
    out: dict[str, str] = {}
    for n in ast.walk(tree):
        if isinstance(n, ast.Assign) and len(n.targets) == 1 and isinstance(n.targets[0], ast.Name):
            v = _fold(n.value, out)
            if v is not None:
                out[n.targets[0].id] = v
    return out


def _fold(node: ast.AST, env: dict[str, str]) -> str | None:
    """Constant-fold to a str, or None if any part is not a known constant."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.Name):
        return env.get(node.id)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        a, b = _fold(node.left, env), _fold(node.right, env)
        return a + b if a is not None and b is not None else None
    if isinstance(node, ast.JoinedStr):
        parts = []
        for v in node.values:
            if isinstance(v, ast.FormattedValue):
                f = _fold(v.value, env)
                if f is None:
                    return None
                parts.append(f)
            else:
                f = _fold(v, env)
                if f is None:
                    return None
                parts.append(f)
        return "".join(parts)
    if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
            and node.func.attr == "join" and len(node.args) == 1
            and isinstance(node.args[0], (ast.List, ast.Tuple))):
        sep = _fold(node.func.value, env)
        items = [_fold(e, env) for e in node.args[0].elts]
        if sep is not None and None not in items:
            return sep.join(items)  # type: ignore[arg-type]
    return None


def _render(node: ast.AST, env: dict[str, str]) -> str:
    """Like _fold but unknown parts become '{}' (to see URL shapes built from variables)."""
    f = _fold(node, env)
    if f is not None:
        return f
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        return _render(node.left, env) + _render(node.right, env)
    if isinstance(node, ast.JoinedStr):
        return "".join(_render(v.value, env) if isinstance(v, ast.FormattedValue)
                       else _render(v, env) for v in node.values)
    return "{}"


# ---------------------------------------------------------------------- the checker

def check_source(src: str, rel: str) -> list[str]:
    tree = ast.parse(src)
    env = _consts(tree)
    parents: dict[int, ast.AST] = {}
    for p in ast.walk(tree):
        for c in ast.iter_child_nodes(p):
            parents[id(c)] = p
    decorators: set[int] = set()  # id() of nodes inside @decorator expressions (route decorators)
    docstrings: set[int] = set()
    for n in ast.walk(tree):
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            for d in n.decorator_list:
                decorators.update(id(x) for x in ast.walk(d))
        if isinstance(n, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            b = n.body
            if b and isinstance(b[0], ast.Expr) and isinstance(b[0].value, ast.Constant):
                docstrings.add(id(b[0].value))

    http_ok = rel in HTTP_ALLOW
    v: list[str] = []

    def flag(node: ast.AST, why: str) -> None:
        v.append(f"{rel}:{getattr(node, 'lineno', '?')}: {why}")

    def is_attr_base(node: ast.AST) -> bool:  # `self.request.retries`: `request` is only a base
        p = parents.get(id(node))
        return isinstance(p, ast.Attribute) and p.value is node

    for n in ast.walk(tree):
        # ---- (1) HTTP write verbs
        if not http_ok:
            if isinstance(n, ast.Attribute) and id(n) not in decorators and not is_attr_base(n):
                if n.attr in WRITE_VERBS:
                    flag(n, f"reference to .{n.attr} (HTTP write verb)")
                elif n.attr in CALL_VERBS and isinstance(parents.get(id(n)), ast.Call):
                    flag(n, f"call to .{n.attr}")
            if isinstance(n, ast.Call):
                f = n.func
                if isinstance(f, ast.Attribute) and f.attr == "stream" and n.args:
                    s = _fold(n.args[0], env)
                    if s is not None and s.upper() in HTTP_METHOD_STRINGS:
                        flag(n, "stream() with a write HTTP method")
                if isinstance(f, ast.Name) and f.id == "getattr" and len(n.args) >= 2:
                    s = _fold(n.args[1], env)
                    if s is not None and (s in WRITE_VERBS or s in CALL_VERBS):
                        flag(n, f"getattr(..., {s!r}) resolves to an HTTP write verb")
                if isinstance(f, (ast.Name, ast.Attribute)):
                    fname = f.id if isinstance(f, ast.Name) else f.attr
                    if fname == "methodcaller" and n.args:
                        s = _fold(n.args[0], env)
                        if s in WRITE_VERBS or s in CALL_VERBS:
                            flag(n, "methodcaller resolves to an HTTP write verb")
                    if fname in {"__import__", "import_module"} and n.args:
                        s = _fold(n.args[0], env)
                        if s is not None and s in BANNED_IMPORTS | {"requests"}:
                            flag(n, f"dynamic import of {s}")
            if isinstance(n, ast.ImportFrom) and (n.module or "") in HTTP_MODULES:
                for a in n.names:
                    if a.name in WRITE_VERBS | CALL_VERBS:
                        flag(n, f"imports {a.name} from {n.module}")
            if isinstance(n, ast.Name) and n.id == "urlopen":
                flag(n, "urlopen")

        # ---- (2) banned HTTP client libraries
        if not http_ok:
            if isinstance(n, ast.Import):
                for a in n.names:
                    if a.name in BANNED_IMPORTS or a.name.split(".")[0] in {
                            "requests", "aiohttp", "urllib3"}:
                        flag(n, f"imports {a.name}")
            if isinstance(n, ast.ImportFrom):
                mod = n.module or ""
                if mod in BANNED_IMPORTS or mod.split(".")[0] in {"requests", "aiohttp", "urllib3"}:
                    flag(n, f"imports from {mod}")
                if mod == "urllib" and any(a.name == "request" for a in n.names):
                    flag(n, "imports urllib.request")
                if mod == "http" and any(a.name == "client" for a in n.names):
                    flag(n, "imports http.client")

        # ---- (3) GitHub write paths / GraphQL mutations in string literals
        if isinstance(n, (ast.Constant, ast.JoinedStr, ast.BinOp)):
            top = not isinstance(parents.get(id(n)), (ast.BinOp, ast.JoinedStr))
            is_str = (isinstance(n, ast.Constant) and isinstance(n.value, str)) or isinstance(
                n, ast.JoinedStr) or (isinstance(n, ast.BinOp) and isinstance(n.op, ast.Add))
            if top and is_str and id(n) not in docstrings and not rel.startswith("mcp/"):
                text = _render(n, env)
                if MUTATION.search(text):
                    flag(n, "GraphQL 'mutation' outside app/mcp/")
                if rel not in LITERAL_ALLOW and GITHUB_WRITE_PATH.search(text):
                    flag(n, f"GitHub write path literal outside app/mcp/: {text[:60]!r}")

        # ---- (4) restricted names
        names: list[str] = []
        if isinstance(n, ast.Name):
            names.append(n.id)
        elif isinstance(n, ast.Attribute):
            names.append(n.attr)
        elif isinstance(n, ast.alias):
            names.append(n.name.split(".")[-1])
        elif isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.append(n.name)
        elif isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in docstrings:
            names.append(n.value)
        elif isinstance(n, ast.BinOp) or isinstance(n, ast.JoinedStr):
            s = _fold(n, env)
            if s:
                names.append(s)
        for name in names:
            allowed = NAME_ALLOW.get(name)
            if allowed is not None and rel not in allowed:
                flag(n, f"reference to {name} outside {sorted(allowed)}")
    return sorted(set(v))


def _app_files():
    for p in sorted(APP.rglob("*.py")):
        yield p.relative_to(APP).as_posix(), p.read_text("utf-8")


# ------------------------------------------------------------------- the repo itself

def test_repo_passes_the_boundary_check():
    bad = [x for rel, src in _app_files() for x in check_source(src, rel)]
    assert bad == []


def test_allow_lists_are_real_not_stale():
    for rel in HTTP_ALLOW:
        assert (APP / rel).is_file(), rel
    for files in NAME_ALLOW.values():
        for rel in files:
            assert (APP / rel).is_file(), rel
    assert MCP_HTTP_ALLOW <= set(HTTP_ALLOW)


def test_only_the_two_mcp_files_may_post():
    mcp_http = {rel for rel in HTTP_ALLOW if rel.startswith("mcp/")}
    assert mcp_http == MCP_HTTP_ALLOW


def _post_calls(rel: str) -> list[ast.Call]:
    tree = ast.parse((APP / rel).read_text("utf-8"))
    return [n for n in ast.walk(tree) if isinstance(n, ast.Call)
            and isinstance(n.func, ast.Attribute) and n.func.attr in WRITE_VERBS]


def test_allowlisted_github_app_posts_are_not_repo_writes():
    calls = _post_calls("services/github_app.py")
    firsts = [c.args[0].id for c in calls if c.args and isinstance(c.args[0], ast.Name)]
    assert len(calls) == 2 and sorted(firsts) == ["gql_path", "path"]
    # the GraphQL document is a query, never a mutation
    src = (APP / "services/github_app.py").read_text("utf-8")
    tree = ast.parse(src)
    strings = [n.value for n in ast.walk(tree) if isinstance(n, ast.Constant)
               and isinstance(n.value, str) and "query(" in n.value]
    assert strings and not any(MUTATION.search(s) for s in strings)


def test_mcp_posts_are_exactly_the_known_two():
    assert len(_post_calls("mcp/github_tools.py")) == 1
    assert len(_post_calls("mcp/token_mint.py")) == 1
    assert all(not _post_calls(rel) for rel, _ in _app_files()
               if rel.startswith("mcp/") and rel not in MCP_HTTP_ALLOW)


# ------------------------------------------------------------- evasion fixtures (must flag)

EVASIONS = {
    "plain post": "import httpx\nhttpx.post(u)",
    "from-import alias": "from httpx import post as p\np(u)",
    "module alias": "import httpx as h\nh.put(u)",
    "assigned bound method": "c = make()\np = c.post\np(u)",
    "getattr concat": 'getattr(c, "po" + "st")(u)',
    "getattr fstring": "getattr(c, f\"{'p'}ost\")(u)",
    "getattr via constant": 'x = "po"\ngetattr(c, x + "st")(u)',
    "getattr join": 'getattr(c, "".join(["de", "lete"]))(u)',
    "methodcaller": 'from operator import methodcaller\nmethodcaller("pa" + "tch")(c)',
    "request()": 'c.request("POST", u)',
    "stream POST": 'c.stream("POST", u)',
    "send()": "c.send(req)",
    "urlopen": "from urllib.request import urlopen\nurlopen(u)",
    "urllib.request attr": "import urllib\nurllib.request.urlopen(u)",
    "requests import": "import requests",
    "requests from": "from requests import Session",
    "urllib.request import": "import urllib.request",
    "from urllib import request": "from urllib import request",
    "http.client": "import http.client",
    "from http import client": "from http import client",
    "aiohttp": "import aiohttp",
    "dynamic import": '__import__("req" + "uests")',
    "importlib": 'import importlib\nimportlib.import_module("aiohttp")',
    "comments url literal": 'U = "https://api.github.com/repos/o/r/issues/1/comments"',
    "issues url fstring": 'U = f"/repos/{r}/issues"',
    "url by concat": 'U = "/repos/" + r + "/issues/" + str(n) + "/comments"',
    "graphql mutation": 'Q = "mutation { addComment(input: {}) { id } }"',
    "mutation concat": 'Q = "mut" + "ation { x }"',
    "execute_approved import": "from app.mcp.gateway import execute_approved",
    "execute_approved attr": "gateway.execute_approved(db, o, i)",
    "execute_approved getattr": 'getattr(g, "execute_" + "approved")',
    "mint token": "mint_installation_token(1, 'a/b', {})",
    "writer": "from app.mcp.github_tools import GitHubWriter",
    "get_github_writer": "w = get_github_writer()",
    "run_write": "run_write('h', 'r', {}, 't')",
    "writer method": "w.post_pr_comment(t, r, 1, 'b')",
    "writer def": "def create_issue(): pass",
}


@pytest.mark.parametrize("name", sorted(EVASIONS))
def test_evasion_is_flagged(name):
    assert check_source(EVASIONS[name], "services/sneaky.py"), name


def test_new_mcp_file_with_a_write_verb_is_flagged():
    src = "import httpx\nhttpx.Client().post(u)"
    assert check_source(src, "mcp/new_tool.py")
    assert not check_source(src, "mcp/github_tools.py")
    assert not check_source(src, "mcp/token_mint.py")
    assert not check_source(src, "services/llm_providers.py")


def test_names_flagged_in_wrong_allowed_file():
    # allow-listed for one name is not allow-listed for another
    assert check_source("mint_installation_token(1)", "services/approvals.py")
    assert check_source("execute_approved(1)", "mcp/token_mint.py")
    assert check_source("run_write(1)", "services/approvals.py")


# ----------------------------------------------------------------- clean snippets (pass)

CLEAN = {
    "route decorators": '@router.post("/x")\ndef f():\n    pass\n'
                        '@router.delete("/y")\ndef g():\n    pass',
    "request attribute base": "def t(self):\n    return self.request.retries",
    "non-write stream": "for ev in router.stream(system, msgs, 10):\n    pass",
    "read-only code": "x = client.get(u)\ny = db.get(M, 1)",
    "docstring words": '"""Mentions execute_approved, mutation and /repos/x/issues in prose."""\n'
                       'def f():\n    """mint_installation_token run_write"""\n',
    "comment words": "# execute_approved mutation\nx = 1",
    "read path": 'U = "/repos/o/r/contents/README.md"',
    "unrelated strings": 's = "mutate things"\nt = f"{a}/{b}"',
    "import httpx for reads": "import httpx\nhttpx.Client()",
}


@pytest.mark.parametrize("name", sorted(CLEAN))
def test_clean_snippet_passes(name):
    assert check_source(CLEAN[name], "services/fine.py") == [], name


def test_allowed_file_may_reference_its_names():
    assert check_source("def execute_approved(): pass", "mcp/gateway.py") == []
    assert check_source("from app.mcp import gateway\ngateway.execute_approved(1)",
                        "services/approvals.py") == []
    assert check_source("c.post(u)", "mcp/github_tools.py") == []
