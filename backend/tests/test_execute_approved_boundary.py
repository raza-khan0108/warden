"""gateway.execute_approved may be referenced only by the approvals service and the gateway.

Scans app/ with the AST so code references (calls, attributes, imports, getattr strings) are
caught while prose in docstrings and comments is not."""
import ast
from pathlib import Path

APP = Path(__file__).resolve().parent.parent / "app"
ALLOWED = {Path("services/approvals.py"), Path("mcp/gateway.py")}
NAME = "execute_approved"


def _references(tree: ast.AST) -> int:
    n = 0
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and node.id == NAME:
            n += 1
        elif isinstance(node, ast.Attribute) and node.attr == NAME:
            n += 1
        elif isinstance(node, ast.alias) and node.name.split(".")[-1] == NAME:
            n += 1
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == NAME:
            n += 1
        elif isinstance(node, ast.Constant) and node.value == NAME:
            n += 1  # getattr(gateway, "execute_approved")
    return n


def _scan(f: Path) -> int:
    return _references(ast.parse(f.read_text(encoding="utf-8")))


def test_execute_approved_only_referenced_by_approvals_and_gateway():
    offenders = [
        str(f.relative_to(APP))
        for f in APP.rglob("*.py")
        if f.relative_to(APP) not in ALLOWED and _scan(f)
    ]
    assert offenders == []
    for rel in ALLOWED:  # the allow-list must be real, not stale
        assert _scan(APP / rel) > 0, rel


def test_scanner_catches_references():
    for src in ("gateway.execute_approved(1)", "from app.mcp.gateway import execute_approved",
                "getattr(g, 'execute_approved')", "execute_approved()"):
        assert _references(ast.parse(src)) > 0
    assert _references(ast.parse('"""execute_approved in prose"""\n# execute_approved')) == 0
