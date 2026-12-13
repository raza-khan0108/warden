"""Structured import graph for the interactive diagram view (no Mermaid, no LLM).

Built from the per-sha `symbol_graph` rows (see services/symbol_graph.py). Every query filters
org_id AND repository_id. Output ordering is deterministic.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agents.diagram import cluster_of
from app.models import SymbolGraph
from app.services.chunking import language_for

MAX_GRAPH_NODES = 250
MAX_DEFS = 8


@dataclass
class RawGraph:
    modules: list[str] = field(default_factory=list)
    edges: list[tuple[str, str]] = field(default_factory=list)  # deduped, no self loops
    defs: dict[str, list[tuple[str, str, int, int]]] = field(default_factory=dict)


def load_raw_graph(db: Session, org_id: uuid.UUID, repo_id: uuid.UUID, sha: str) -> RawGraph:
    rows = db.execute(
        select(
            SymbolGraph.path, SymbolGraph.kind, SymbolGraph.name, SymbolGraph.target,
            SymbolGraph.start_line, SymbolGraph.end_line, SymbolGraph.meta,
        ).where(
            SymbolGraph.org_id == org_id,
            SymbolGraph.repository_id == repo_id,
            SymbolGraph.commit_sha == sha,
        )
    ).all()
    modules = sorted({r.path for r in rows if r.kind == "module"})
    mod = set(modules)
    edges = sorted(
        {
            (r.path, r.target)
            for r in rows
            if r.kind == "import"
            and r.target
            and (r.meta or {}).get("internal") is True
            and r.path != r.target
            and r.path in mod
            and r.target in mod
        }
    )
    defs: dict[str, list[tuple[str, str, int, int]]] = {}
    for r in rows:
        if r.kind == "definition" and r.start_line is not None:
            kind = str((r.meta or {}).get("type") or "symbol")
            defs.setdefault(r.path, []).append(
                (r.name, kind, r.start_line, r.end_line or r.start_line)
            )
    return RawGraph(modules, edges, defs)


def top_definitions(items: list[tuple[str, str, int, int]], limit: int = MAX_DEFS) -> list[dict]:
    """Top-level symbols first (largest first), then nested; the kept ones in line order."""
    ranked = sorted(items, key=lambda d: ("." in d[0], -(d[3] - d[2]), d[2], d[0]))[:limit]
    ranked.sort(key=lambda d: ("." in d[0], d[2], d[0]))
    return [{"name": n, "kind": k, "start_line": s, "end_line": e} for n, k, s, e in ranked]


def disambiguate_labels(paths: list[str]) -> dict[str, str]:
    """basename, or the shortest unique trailing path suffix when basenames collide."""
    by_base: dict[str, list[str]] = {}
    for p in paths:
        by_base.setdefault(p.rsplit("/", 1)[-1], []).append(p)
    labels: dict[str, str] = {}
    for base, group in by_base.items():
        if len(group) == 1:
            labels[group[0]] = base
            continue
        for p in group:
            parts = p.split("/")
            n = 2
            while n < len(parts):
                suffix = "/".join(parts[-n:])
                if sum(1 for q in group if q.endswith("/" + suffix) or q == suffix) == 1:
                    break
                n += 1
            labels[p] = "/".join(parts[-n:])
    return labels


def build_graph(raw: RawGraph, sha: str, cap: int = MAX_GRAPH_NODES) -> dict:
    degree: dict[str, int] = {m: 0 for m in raw.modules}
    for a, b in raw.edges:
        degree[a] += 1
        degree[b] += 1
    ranked = sorted(raw.modules, key=lambda p: (-degree[p], p))
    kept = sorted(ranked[:cap])
    keep = set(kept)
    edges = [(a, b) for a, b in raw.edges if a in keep and b in keep]
    indeg: dict[str, int] = dict.fromkeys(kept, 0)
    outdeg: dict[str, int] = dict.fromkeys(kept, 0)
    for a, b in edges:
        outdeg[a] += 1
        indeg[b] += 1
    labels = disambiguate_labels(kept)
    nodes = [
        {
            "id": p,
            "path": p,
            "label": labels[p],
            "folder": cluster_of(p),
            "language": language_for(p),
            "in_degree": indeg[p],
            "out_degree": outdeg[p],
            "definitions": top_definitions(raw.defs.get(p, [])),
        }
        for p in kept
    ]
    counts: dict[str, int] = {}
    for p in kept:
        f = cluster_of(p)
        counts[f] = counts.get(f, 0) + 1
    folders = [
        {"id": f, "label": f or "(root)", "count": counts[f]} for f in sorted(counts)
    ]
    return {
        "sha": sha,
        "truncated": len(raw.modules) > cap,
        "total_modules": len(raw.modules),
        "total_edges": len(raw.edges),
        "nodes": nodes,
        "edges": [{"source": a, "target": b} for a, b in edges],
        "folders": folders,
    }
