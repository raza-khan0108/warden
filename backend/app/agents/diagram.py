"""Diagram agent: symbol graph -> validated Mermaid `flowchart LR`. Deterministic, no LLM.

LangGraph pipeline: load_graph -> select -> render_mermaid -> validate -> (ok: end |
fallback: retry `select` with a smaller node cap | give up: empty result with a message).
Read-only: no GitHub calls. Every run is recorded in `agent_runs` (org scoped).
"""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, TypedDict

from langgraph.graph import END, StateGraph
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import AgentRun, Repository, SymbolGraph
from app.services.symbol_graph import ensure_graph
from app.services.tracing import get_tracer

AGENT_NAME = "diagram"
STATUS_OK = "completed"
STATUS_FAILED = "failed"

NODE_CAPS = (40, 20, 10)  # first attempt, then fallbacks
MAX_NODES = 60
MAX_EDGES = 150
MAX_BYTES = 8 * 1024
MAX_LABEL = 60

# ------------------------------------------------------------------ sanitising

_LABEL_OK = re.compile(r"[^\w .\/@+\-,=~!$*?:^]", re.UNICODE)
_LABEL_BAD_WORDS = re.compile(r"(?i)javascript:|href|%%")


def sanitize_label(text: str) -> str:
    """Keep only a conservative charset; drop quotes, brackets, backticks, <>, ;, %%, newlines."""
    s = _LABEL_OK.sub("", str(text))
    s = _LABEL_BAD_WORDS.sub("", s)
    s = re.sub(r"\s+", " ", s).strip()[:MAX_LABEL]
    return s or "_"


# ------------------------------------------------------------------- validator

_LBL = r'"[\w .\/@+\-,=~!$*?:^]*"'
_RE_HEADER = re.compile(r"^flowchart LR$")
_RE_SUBGRAPH = re.compile(rf"^\s*subgraph (c\d+)\[{_LBL}\]$")
_RE_END = re.compile(r"^\s*end$")
_RE_NODE = re.compile(rf"^\s*(n\d+)\[{_LBL}\]$")
_RE_EDGE = re.compile(r"^\s*(n\d+) --> (n\d+)$")
_FORBIDDEN = ("href", "javascript:", "<", "%%{init", "%%")
_RE_CLICK = re.compile(r"(?i)^\s*click\b")


def validate_mermaid(text: str) -> list[str]:
    """Pure-python validation. Returns a list of error strings (empty = valid)."""
    errors: list[str] = []
    if len(text.encode("utf-8")) > MAX_BYTES:
        errors.append(f"diagram exceeds {MAX_BYTES} bytes")
    low = text.lower()
    for bad in _FORBIDDEN:
        if bad in low:
            errors.append(f"forbidden token {bad!r}")
    lines = text.split("\n")
    if not lines or not _RE_HEADER.match(lines[0]):
        errors.append("must start with 'flowchart LR'")
    declared: set[str] = set()
    edges: set[tuple[str, str]] = set()
    edge_list: list[tuple[str, str]] = []
    depth = 0
    for i, line in enumerate(lines[1:], start=2):
        if not line.strip():
            continue
        if _RE_CLICK.match(line):
            errors.append(f"line {i}: 'click' is not allowed")
        elif _RE_SUBGRAPH.match(line):
            depth += 1
            if depth > 1:
                errors.append(f"line {i}: nested subgraphs are not allowed")
        elif _RE_END.match(line):
            depth -= 1
            if depth < 0:
                errors.append(f"line {i}: 'end' without subgraph")
                depth = 0
        elif (m := _RE_NODE.match(line)) is not None:
            if m.group(1) in declared:
                errors.append(f"line {i}: duplicate node {m.group(1)}")
            declared.add(m.group(1))
        elif (m := _RE_EDGE.match(line)) is not None:
            edge_list.append((m.group(1), m.group(2)))
            edges.add((m.group(1), m.group(2)))
        else:
            errors.append(f"line {i}: disallowed construct")
    if depth != 0:
        errors.append("unbalanced subgraph/end")
    for a, b in edge_list:
        for ep in (a, b):
            if ep not in declared:
                errors.append(f"edge endpoint {ep} is not declared")
    if len(declared) > MAX_NODES:
        errors.append(f"too many nodes ({len(declared)} > {MAX_NODES})")
    if len(edge_list) > MAX_EDGES:
        errors.append(f"too many edges ({len(edge_list)} > {MAX_EDGES})")
    # stable de-duplication, keep order
    return list(dict.fromkeys(errors))


# --------------------------------------------------------------- pure selection


def cluster_of(path: str) -> str:
    """Top-level directory cluster: up to the first two directory components."""
    parts = path.split("/")[:-1]
    return "/".join(parts[:2]) if parts else ""


def select_graph(
    modules: list[str], edges: list[tuple[str, str]], cap: int
) -> tuple[list[str], list[tuple[str, str]], bool]:
    """Pick up to `cap` connected modules by import degree; edges between them, deduped."""
    mod = set(modules)
    uniq = sorted({(a, b) for a, b in edges if a != b and a in mod and b in mod})
    degree: dict[str, int] = {}
    for a, b in uniq:
        degree[a] = degree.get(a, 0) + 1
        degree[b] = degree.get(b, 0) + 1
    ranked = sorted(degree, key=lambda p: (-degree[p], p))
    chosen = ranked[:cap]
    truncated = len(ranked) > cap
    keep = set(chosen)
    sel_edges = [(a, b) for a, b in uniq if a in keep and b in keep]
    if len(sel_edges) > MAX_EDGES:
        sel_edges = sel_edges[:MAX_EDGES]
        truncated = True
    return sorted(chosen), sel_edges, truncated


def render_mermaid(nodes: list[str], edges: list[tuple[str, str]]) -> str:
    ids = {p: f"n{i}" for i, p in enumerate(nodes, start=1)}
    groups: dict[str, list[str]] = {}
    for p in nodes:
        groups.setdefault(cluster_of(p), []).append(p)
    out = ["flowchart LR"]
    ci = 0
    for cl in sorted(groups):
        members = groups[cl]
        if cl:
            ci += 1
            out.append(f'  subgraph c{ci}["{sanitize_label(cl)}"]')
        pad = "    " if cl else "  "
        for p in members:
            out.append(f'{pad}{ids[p]}["{sanitize_label(p.rsplit("/", 1)[-1])}"]')
        if cl:
            out.append("  end")
    for a, b in edges:
        out.append(f"  {ids[a]} --> {ids[b]}")
    return "\n".join(out)


# ------------------------------------------------------------------- the graph


class DiagramState(TypedDict, total=False):
    modules: list[str]
    edges: list[tuple[str, str]]
    caps: list[int]  # remaining caps, first is current
    sel_nodes: list[str]
    sel_edges: list[tuple[str, str]]
    truncated: bool
    mermaid: str
    errors: list[str]
    message: str | None
    done: bool


@dataclass
class DiagramResult:
    mermaid: str
    nodes: int
    edges: int
    truncated: bool
    message: str | None = None


def _build_graph(load):
    def n_load(state: DiagramState) -> DiagramState:
        modules, edges = load()
        return {"modules": modules, "edges": edges, "caps": list(NODE_CAPS), "message": None}

    def n_select(state: DiagramState) -> DiagramState:
        nodes, edges, trunc = select_graph(state["modules"], state["edges"], state["caps"][0])
        return {"sel_nodes": nodes, "sel_edges": edges, "truncated": trunc}

    def n_render(state: DiagramState) -> DiagramState:
        if not state["sel_nodes"]:
            return {"mermaid": ""}
        return {"mermaid": render_mermaid(state["sel_nodes"], state["sel_edges"])}

    def n_validate(state: DiagramState) -> DiagramState:
        if not state["mermaid"]:
            return {"errors": [], "done": True}
        errs = validate_mermaid(state["mermaid"])
        return {"errors": errs, "done": not errs}

    def n_fallback(state: DiagramState) -> DiagramState:
        caps = state["caps"][1:]
        if caps:
            return {"caps": caps}
        return {
            "caps": [],
            "mermaid": "",
            "sel_nodes": [],
            "sel_edges": [],
            "truncated": False,
            "message": "Diagram could not be generated safely: validation failed "
            f"({'; '.join(state.get('errors', []))[:200]}).",
            "done": True,
        }

    g = StateGraph(DiagramState)
    g.add_node("load_graph", n_load)
    g.add_node("select", n_select)
    g.add_node("render_mermaid", n_render)
    g.add_node("validate", n_validate)
    g.add_node("fallback", n_fallback)
    g.set_entry_point("load_graph")
    g.add_edge("load_graph", "select")
    g.add_edge("select", "render_mermaid")
    g.add_edge("render_mermaid", "validate")
    g.add_conditional_edges(
        "validate",
        lambda s: "end" if s.get("done") else "fallback",
        {"end": END, "fallback": "fallback"},
    )
    g.add_conditional_edges(
        "fallback", lambda s: "end" if s.get("done") else "select", {"end": END, "select": "select"}
    )
    return g.compile()


def generate_diagram(load) -> DiagramResult:
    """Run the pipeline. `load()` -> (module paths, internal import edges)."""
    final: dict[str, Any] = _build_graph(load).invoke({})
    nodes = final.get("sel_nodes", [])
    msg = final.get("message")
    if not final.get("mermaid") and not msg:
        msg = "No internal imports were found between modules, so there is nothing to draw."
    return DiagramResult(
        mermaid=final.get("mermaid", ""),
        nodes=len(nodes),
        edges=len(final.get("sel_edges", [])),
        truncated=bool(final.get("truncated")),
        message=msg,
    )


def _load_from_db(db: Session, org_id: uuid.UUID, repo_id: uuid.UUID, sha: str):
    def load():
        rows = db.execute(
            select(SymbolGraph.path, SymbolGraph.kind, SymbolGraph.target, SymbolGraph.meta).where(
                SymbolGraph.org_id == org_id,
                SymbolGraph.repository_id == repo_id,
                SymbolGraph.commit_sha == sha,
                SymbolGraph.kind.in_(("module", "import")),
            )
        ).all()
        modules = sorted({p for p, k, _, _ in rows if k == "module"})
        edges = sorted(
            {
                (p, t)
                for p, k, t, m in rows
                if k == "import" and t and (m or {}).get("internal") is True
            }
        )
        return modules, edges

    return load


def run_diagram(
    db: Session, org_id: uuid.UUID, repo: Repository, trigger: str = "api"
) -> tuple[DiagramResult, AgentRun]:
    """Build/refresh the symbol graph, generate the diagram, record an agent_runs row."""
    trace = get_tracer().start_trace(
        "diagram", input={"repository_id": str(repo.id), "sha": repo.last_indexed_sha}
    )
    run = AgentRun(
        org_id=org_id,
        repository_id=repo.id,
        agent_name=AGENT_NAME,
        trigger=trigger,
        status="running",
        input={"repository_id": str(repo.id), "sha": repo.last_indexed_sha},
        trace_id=trace.trace_id,
        started_at=datetime.now(UTC),
    )
    db.add(run)
    db.commit()
    run_id = run.id
    try:
        sha = ensure_graph(db, org_id, repo)
        result = generate_diagram(_load_from_db(db, org_id, repo.id, sha))
    except Exception:
        db.rollback()
        failed = db.scalar(select(AgentRun).where(AgentRun.id == run_id, AgentRun.org_id == org_id))
        if failed is not None:
            failed.status = STATUS_FAILED
            failed.output = {"error": "diagram generation failed"}
            failed.finished_at = datetime.now(UTC)
            db.commit()
        trace.end(output={"status": STATUS_FAILED})
        trace.flush()
        raise
    run.status = STATUS_OK
    run.output = {
        "nodes": result.nodes,
        "edges": result.edges,
        "truncated": result.truncated,
        **({"message": result.message} if result.message else {}),
    }
    run.finished_at = datetime.now(UTC)
    db.commit()
    trace.end(output=run.output)
    trace.flush()
    return result, run
