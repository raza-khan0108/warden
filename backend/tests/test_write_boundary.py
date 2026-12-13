"""Guard: GitHub write HTTP calls and GitHubWriter use live only under app/mcp/ (+ allow-list)."""
import re
from pathlib import Path

APP = Path(__file__).resolve().parent.parent / "app"

# (relative posix path, reason). Token exchange and read-only GraphQL blame POST only.
ALLOWED_HTTP_WRITE = {
    "services/github_app.py": "installation token exchange + read-only GraphQL blame query",
    "services/github_oauth.py": "OAuth code exchange (not a GitHub repo write)",
    "services/llm_providers.py": "LLM provider streaming POST (not GitHub)",
}
HTTP_WRITE = re.compile(
    r"\.(post|put|patch|delete)\(|\.request\(|\.stream\(\s*[\"'](?:POST|PUT|PATCH|DELETE)"
)
WRITER_USE = re.compile(
    r"\b(?:HttpGitHubWriter|FakeGitHubWriter|get_github_writer|run_write|"
    r"post_pr_comment\(|create_issue\()"
)
# Only the gateway may reach the write path; approvals goes through gateway.execute_approved.
WRITER_ALLOWED = {"mcp/github_tools.py", "mcp/gateway.py"}


def _files():
    for p in APP.rglob("*.py"):
        yield p.relative_to(APP).as_posix(), p.read_text("utf-8")


def _code(src: str) -> str:
    return "\n".join(ln for ln in src.splitlines() if not ln.lstrip().startswith("#"))


def test_no_http_writes_outside_mcp():
    bad = []
    for rel, src in _files():
        if rel.startswith("mcp/") or rel in ALLOWED_HTTP_WRITE:
            continue
        # FastAPI route decorators are not outbound calls.
        code = re.sub(r"@\w+\.(post|put|patch|delete)\(", "", _code(src))
        if HTTP_WRITE.search(code):
            bad.append(rel)
    assert not bad, f"outbound write HTTP call outside app/mcp/: {bad}"


def test_writer_only_reachable_from_gateway():
    bad = []
    for rel, src in _files():
        if rel.startswith("mcp/") and rel in WRITER_ALLOWED:
            continue
        if rel.startswith("mcp/"):
            # other mcp files must not touch the writer either
            if WRITER_USE.search(_code(src)):
                bad.append(rel)
            continue
        if WRITER_USE.search(_code(src)):
            bad.append(rel)
    assert not bad, f"GitHubWriter / write path referenced outside gateway: {bad}"


def test_allowlisted_github_app_posts_are_not_repo_writes():
    src = (APP / "services/github_app.py").read_text("utf-8")
    posts = re.findall(r"\.post\(([^)]*)", src)
    assert len(posts) == 2
    assert any(p.startswith("path") for p in posts)
    assert any("gql_path" in p for p in posts)
