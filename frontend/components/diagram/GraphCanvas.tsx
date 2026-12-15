"use client";

import "@xyflow/react/dist/style.css";
import { useCallback, useEffect, useId, useMemo, useRef, useState } from "react";
import {
  Background,
  MarkerType,
  MiniMap,
  ReactFlow,
  ReactFlowProvider,
  useReactFlow,
  type Edge,
  type Node,
} from "@xyflow/react";
import type { GraphOut } from "../../lib/viewer";
import { Dialog } from "../Dialog";
import { EmptyRow } from "../EmptyRow";
import { Skeleton } from "../Skeleton";
import { CodeViewerDialog, type ViewerTarget } from "../CodeViewerDialog";
import { FileNode, type FileFlowNode } from "./FileNode";
import { FolderNode, type FolderFlowNode } from "./FolderNode";
import { Legend } from "./Legend";
import { SidePanel } from "./SidePanel";
import { Toolbar } from "./Toolbar";
import { layoutModel, type Layout } from "./layout";
import {
  allFolderIds,
  buildMermaid,
  buildModel,
  defaultCollapsed,
  effectiveCollapsed,
  importsOf,
  matchSet,
  neighborsOf,
  type Model,
} from "./model";
import { buildSvg, downloadBlob, svgToPng } from "./export";

const LARGE_VISIBLE = 60;
const NOTE_FILES = 100;
const nodeTypes = { file: FileNode, folder: FolderNode };

const storageKey = (repoId: string) => `warden.diagram.collapsed.${repoId}`;

function loadCollapsed(graph: GraphOut, repoId: string): Set<string> {
  try {
    const raw = window.localStorage.getItem(storageKey(repoId));
    if (raw) {
      const j = JSON.parse(raw);
      if (Array.isArray(j)) {
        const known = new Set(allFolderIds(graph));
        const saved = new Set(j.filter((x): x is string => typeof x === "string" && known.has(x)));
        // A remembered "everything expanded" on a big repo would open as a hairball: ignore it.
        if (buildModel(graph, saved).files.length <= NOTE_FILES) return saved;
      }
    }
  } catch {
    /* storage unavailable or corrupt: fall back to the default */
  }
  return defaultCollapsed(graph);
}

function saveCollapsed(repoId: string, set: Set<string>) {
  try {
    window.localStorage.setItem(storageKey(repoId), JSON.stringify(Array.from(set)));
  } catch {
    /* ignore */
  }
}

const reducedMotion = () =>
  typeof window !== "undefined" && !!window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;

function useIsNarrow() {
  const [narrow, setNarrow] = useState(false);
  useEffect(() => {
    if (!window.matchMedia) return;
    const mq = window.matchMedia("(max-width: 767px)");
    const on = () => setNarrow(mq.matches);
    on();
    mq.addEventListener?.("change", on);
    return () => mq.removeEventListener?.("change", on);
  }, []);
  return narrow;
}

export type GraphCanvasProps = {
  graph: GraphOut;
  orgId: string;
  repoId: string;
  repoName?: string;
};

function Inner({ graph, orgId, repoId, repoName }: GraphCanvasProps) {
  const rf = useReactFlow();
  const titleId = useId();
  const wrap = useRef<HTMLDivElement>(null);
  const searchRef = useRef<HTMLInputElement>(null);
  const narrow = useIsNarrow();

  const [collapsed, setCollapsed] = useState<Set<string>>(() => defaultCollapsed(graph));
  const [prefsLoaded, setPrefsLoaded] = useState(false);
  const [query, setQuery] = useState("");
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [hoverId, setHoverId] = useState<string | null>(null);
  const [viewer, setViewer] = useState<ViewerTarget | null>(null);
  const [status, setStatus] = useState("");
  const [laid, setLaid] = useState<{ model: Model; layout: Layout } | null>(null);
  const [layoutErr, setLayoutErr] = useState(false);
  const focusAfterLayout = useRef<string | null>(null);

  // Load the remembered collapsed/expanded preference after mount (SSR-safe).
  useEffect(() => {
    setCollapsed(loadCollapsed(graph, repoId));
    setPrefsLoaded(true);
  }, [graph, repoId]);

  const matches = useMemo(() => matchSet(graph, query), [graph, query]);
  const effective = useMemo(() => effectiveCollapsed(graph, collapsed, matches), [graph, collapsed, matches]);
  const model = useMemo(() => buildModel(graph, effective), [graph, effective]);

  useEffect(() => {
    if (!prefsLoaded) return;
    let live = true;
    setLayoutErr(false);
    layoutModel(model)
      .then((layout) => {
        if (live) setLaid({ model, layout });
      })
      .catch(() => {
        if (live) setLayoutErr(true);
      });
    return () => {
      live = false;
    };
  }, [model, prefsLoaded]);

  const toggleFolder = useCallback(
    (folder: string) => {
      focusAfterLayout.current = `folder:${folder}`;
      setCollapsed((prev) => {
        const next = new Set(prev);
        if (next.has(folder)) next.delete(folder);
        else next.add(folder);
        saveCollapsed(repoId, next);
        return next;
      });
    },
    [repoId],
  );
  const setAll = (collapse: boolean) => {
    const next = collapse ? new Set(allFolderIds(graph)) : new Set<string>();
    setCollapsed(next);
    saveCollapsed(repoId, next);
  };

  // Fit a rectangle (flow coordinates) into the canvas, capped at maxZoom and centred.
  const fitRect = (x: number, y: number, w: number, h: number, padding: number, duration: number, maxZoom: number, minZoom = 0.05) => {
    const el = wrap.current;
    const cw = el?.clientWidth || 800;
    // Keep the bottom strip free for the legend, and the right corner is the minimap.
    const reserve = 56;
    const ch = (el?.clientHeight || 500) - reserve;
    const zoom = Math.min(maxZoom, Math.max(minZoom, Math.min(cw / (w * (1 + padding * 2)), ch / (h * (1 + padding * 2)))));
    // If the rectangle does not fit at the minimum readable zoom, anchor its top-left corner.
    const fits = w * zoom <= cw && h * zoom <= ch;
    rf.setViewport(
      fits
        ? { x: cw / 2 - (x + w / 2) * zoom, y: ch / 2 - (y + h / 2) * zoom, zoom }
        : { x: 24 - x * zoom, y: 16 - y * zoom, zoom },
      { duration },
    );
  };

  // Fit after each layout from the layout bounds (does not depend on node measurement,
  // so the first paint is already fitted). Search fits to the matched files instead.
  useEffect(() => {
    if (!laid) return;
    const run = () => {
      const duration = reducedMotion() ? 0 : 200;
      const boxes = laid.layout.boxes;
      const target = focusAfterLayout.current;
      focusAfterLayout.current = null;
      const fitBoxes = (ids: string[], padding: number, maxZoom: number, minZoom = 0.05) => {
        const bs = ids.map((i) => boxes[i]).filter(Boolean);
        if (!bs.length) return false;
        const x1 = Math.min(...bs.map((b) => b.ax));
        const y1 = Math.min(...bs.map((b) => b.ay));
        const x2 = Math.max(...bs.map((b) => b.ax + b.w));
        const y2 = Math.max(...bs.map((b) => b.ay + b.h));
        fitRect(x1, y1, x2 - x1, y2 - y1, padding, duration, maxZoom, minZoom);
        return true;
      };
      if (target && fitBoxes([target], 0.15, 1.1, 0.75)) return;
      if (matches.size > 0 && fitBoxes(Array.from(matches), 0.3, 1.2)) return;
      fitBoxes(Object.keys(boxes), 0.06, 1.2);
    };
    const id = requestAnimationFrame(run);
    return () => cancelAnimationFrame(id);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [laid]);

  const focusId = hoverId ?? selectedId;
  const folderMatches = useMemo(() => {
    const m = new Map<string, number>();
    for (const n of graph.nodes) if (matches.has(n.id) && n.folder) m.set(n.folder, (m.get(n.folder) ?? 0) + 1);
    return m;
  }, [graph, matches]);
  const nodes = useMemo<Node[]>(() => {
    if (!laid) return [];
    const { model: m, layout } = laid;
    const near = focusId ? neighborsOf(m.edges, focusId) : null;
    const dimBy = (id: string) => !!focusId && id !== focusId && !near!.has(id);
    const out: Node[] = [];
    for (const f of m.folders) {
      const b = layout.boxes[f.id];
      if (!b) continue;
      const matchCount = matches.size ? (folderMatches.get(f.folder) ?? 0) : 0;
      const hasMatch = matchCount > 0;
      const dim = matches.size > 0 ? !hasMatch : dimBy(f.id) && !f.files.some((id) => id === focusId || near?.has(id));
      out.push({
        id: f.id,
        type: "folder",
        position: { x: b.x, y: b.y },
        width: b.w,
        height: b.h,
        zIndex: f.collapsed ? 1 : 0,
        selectable: false,
        draggable: false,
        focusable: true,
        ariaLabel: `${f.collapsed ? "Collapsed" : "Expanded"} folder ${f.label}, ${f.count} files`,
        data: { label: f.label, folder: f.folder, count: f.count, collapsed: f.collapsed, dim, matchCount, onToggle: toggleFolder },
      } as FolderFlowNode);
    }
    for (const n of m.files) {
      const b = layout.boxes[n.id];
      if (!b) continue;
      const match = matches.has(n.id);
      const dim = matches.size > 0 ? !match : dimBy(n.id);
      out.push({
        id: n.id,
        type: "file",
        position: { x: b.x, y: b.y },
        parentId: b.parent,
        width: b.w,
        height: b.h,
        zIndex: 2,
        draggable: false,
        focusable: true,
        ariaLabel: `${n.path}, imports ${n.out_degree}, imported by ${n.in_degree}`,
        data: { node: n, dim, selected: n.id === selectedId, match },
      } as FileFlowNode);
    }
    return out;
  }, [laid, focusId, selectedId, matches, folderMatches, toggleFolder]);

  const large = (laid?.model.files.length ?? 0) > LARGE_VISIBLE;
  const edges = useMemo<Edge[]>(() => {
    if (!laid) return [];
    return laid.model.edges.map((e) => {
      const hot = !!focusId && (e.source === focusId || e.target === focusId);
      const faded = (!!focusId && !hot) || (matches.size > 0 && !(matches.has(e.source) || matches.has(e.target)));
      return {
        id: e.id,
        source: e.source,
        target: e.target,
        type: large ? "straight" : "default",
        zIndex: hot ? 3 : 1,
        label: e.count > 1 && (!large || hot) ? String(e.count) : undefined,
        labelStyle: { fontSize: 11, fontWeight: 700, fill: "var(--text-dark)" },
        labelBgStyle: { fill: "var(--bg-card)" },
        labelBgBorderRadius: 8,
        markerEnd: { type: MarkerType.ArrowClosed, color: hot ? "var(--accent)" : "var(--bg-dark)", width: 14, height: 14 },
        style: {
          stroke: hot ? "var(--accent)" : "var(--bg-dark)",
          strokeWidth: hot ? 2.5 : large ? 0.75 : Math.min(1.25 + e.count / 4, 3),
          opacity: faded ? 0.08 : hot ? 1 : large ? 0.14 : 0.55,
        },
        focusable: false,
        selectable: false,
      } as Edge;
    });
  }, [laid, focusId, matches, large]);

  const selectedNode = useMemo(() => graph.nodes.find((n) => n.id === selectedId) ?? null, [graph, selectedId]);
  const rel = useMemo(() => (selectedId ? importsOf(graph, selectedId) : { imports: [], importedBy: [] }), [graph, selectedId]);

  const openCode = useCallback(
    (path: string, startLine = 1, endLine = 1) =>
      setViewer({ orgId, repoId, repoName, path, sha: graph.sha, startLine, endLine }),
    [orgId, repoId, repoName, graph.sha],
  );

  // Select a file (also from the neighbour lists): make sure its folder is open and center it.
  const selectFile = useCallback(
    (id: string) => {
      setSelectedId(id);
      const n = graph.nodes.find((x) => x.id === id);
      if (n?.folder) {
        setCollapsed((prev) => {
          if (!prev.has(n.folder)) return prev;
          const next = new Set(prev);
          next.delete(n.folder);
          saveCollapsed(repoId, next);
          return next;
        });
      }
      const b = laid?.layout.boxes[id];
      if (b) rf.setCenter(b.ax + b.w / 2, b.ay + b.h / 2, { zoom: Math.max(rf.getZoom(), 0.9), duration: reducedMotion() ? 0 : 200 });
    },
    [graph, laid, rf, repoId],
  );

  useEffect(() => {
    function onKey(e: KeyboardEvent) {
      const t = e.target as HTMLElement | null;
      const typing = !!t && (t.tagName === "INPUT" || t.tagName === "TEXTAREA" || t.isContentEditable);
      if (e.key === "/" && !typing && !viewer) {
        e.preventDefault();
        searchRef.current?.focus();
      }
    }
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [viewer]);

  function onCanvasKey(e: React.KeyboardEvent) {
    if (e.key === "Escape") {
      setSelectedId(null);
      setHoverId(null);
      return;
    }
    const el = (e.target as HTMLElement).closest<HTMLElement>("[data-id]");
    if (!el) return;
    const id = el.getAttribute("data-id")!;
    if (e.key === "Enter" && graph.nodes.some((n) => n.id === id)) {
      e.preventDefault();
      selectFile(id);
      return;
    }
    const fwd = e.key === "ArrowRight" || e.key === "ArrowDown";
    const back = e.key === "ArrowLeft" || e.key === "ArrowUp";
    if (!fwd && !back) return;
    e.preventDefault();
    const all = Array.from(wrap.current?.querySelectorAll<HTMLElement>(".react-flow__node[data-id]") ?? []);
    const i = all.indexOf(el);
    const next = all[i + (fwd ? 1 : -1)];
    next?.focus();
  }

  const flash = (msg: string) => {
    setStatus(msg);
    setTimeout(() => setStatus(""), 2500);
  };

  async function exportSvg() {
    if (!laid) return;
    const svg = buildSvg(laid.model, laid.layout);
    downloadBlob(new Blob([svg], { type: "image/svg+xml" }), `${repoName?.replace("/", "-") ?? "graph"}-imports.svg`);
    flash("SVG downloaded");
  }
  async function exportPng() {
    if (!laid) return;
    try {
      const svg = buildSvg(laid.model, laid.layout);
      const w = Math.ceil(laid.layout.width + 48);
      const h = Math.ceil(laid.layout.height + 48);
      const png = await svgToPng(svg, w, h);
      downloadBlob(png, `${repoName?.replace("/", "-") ?? "graph"}-imports.png`);
      flash("PNG downloaded");
    } catch {
      flash("PNG export failed");
    }
  }
  async function copyMermaid() {
    if (!laid) return;
    try {
      await navigator.clipboard.writeText(buildMermaid(laid.model));
      flash("Mermaid copied");
    } catch {
      flash("Copy failed");
    }
  }

  const panel = selectedNode ? (
    <SidePanel
      node={selectedNode}
      imports={rel.imports}
      importedBy={rel.importedBy}
      onSelect={selectFile}
      onOpenCode={openCode}
      onClose={() => setSelectedId(null)}
      titleId={titleId}
    />
  ) : null;

  const noMatches = query.trim() !== "" && matches.size === 0;

  return (
    <div className="flex flex-col gap-sm">
      <Toolbar
        ref={searchRef}
        query={query}
        onQuery={setQuery}
        matchCount={query.trim() ? matches.size : null}
        onExpandAll={() => setAll(false)}
        onCollapseAll={() => setAll(true)}
        onFit={() => {
          const bs = Object.values(laid?.layout.boxes ?? {});
          if (!bs.length) return;
          const x1 = Math.min(...bs.map((b) => b.ax));
          const y1 = Math.min(...bs.map((b) => b.ay));
          const x2 = Math.max(...bs.map((b) => b.ax + b.w));
          const y2 = Math.max(...bs.map((b) => b.ay + b.h));
          fitRect(x1, y1, x2 - x1, y2 - y1, 0.06, reducedMotion() ? 0 : 200, 1.2);
        }}
        onZoomIn={() => rf.zoomIn({ duration: reducedMotion() ? 0 : 150 })}
        onZoomOut={() => rf.zoomOut({ duration: reducedMotion() ? 0 : 150 })}
        onExportPng={exportPng}
        onExportSvg={exportSvg}
        onCopyMermaid={copyMermaid}
        status={status}
      />
      {(laid?.model.files.length ?? 0) > NOTE_FILES && (
        <p role="note" className="rounded-field bg-bg-hatch px-md py-xs text-sm text-muted">
          Large graph: expand folders one at a time for a readable view. Hover or select a file to see its imports.
        </p>
      )}
      <div className="flex flex-col gap-sm md:flex-row">
        <div
          ref={wrap}
          onKeyDown={onCanvasKey}
          data-testid="graph-canvas"
          style={{ ["--xy-background-color" as string]: "var(--bg-cream)" }}
          className="relative h-[70vh] min-h-[420px] w-full min-w-0 overflow-hidden md:w-auto md:flex-1 rounded-card bg-bg-cream"
        >
          {layoutErr && (
            <p role="alert" className="p-md text-danger">
              Could not lay out the graph.
            </p>
          )}
          {!laid && !layoutErr && <Skeleton className="absolute inset-0 h-full w-full" />}
          {noMatches && (
            <div className="absolute left-1/2 top-md z-10 -translate-x-1/2">
              <EmptyRow label={`No files match "${query.trim()}"`} />
            </div>
          )}
          <ReactFlow
            nodes={nodes}
            edges={edges}
            nodeTypes={nodeTypes}
            className="light"
            style={{ backgroundColor: "var(--bg-cream)", ["--xy-background-color" as string]: "var(--bg-cream)" }}
            nodesDraggable={false}
            nodesConnectable={false}
            elementsSelectable={false}
            minZoom={0.05}
            maxZoom={2}
            onlyRenderVisibleElements={nodes.length > 150}
            onNodeMouseEnter={(_, n) => n.type === "file" && setHoverId(n.id)}
            onNodeMouseLeave={() => setHoverId(null)}
            onNodeClick={(_, n) => n.type === "file" && selectFile(n.id)}
            onNodeDoubleClick={(_, n) => n.type === "file" && openCode(n.id)}
            onPaneClick={() => setSelectedId(null)}
            zoomOnDoubleClick={false}
            aria-label="Import graph. Use Tab or arrow keys to move between files, Enter to open details, Escape to clear."
          >
            <Background color="var(--bg-hatch-stripe)" bgColor="var(--bg-cream)" gap={24} />
            {!narrow && (
            <MiniMap
              pannable
              zoomable
              ariaLabel="Graph minimap"
              nodeColor={(n) => (n.id === selectedId ? "var(--accent)" : n.type === "folder" ? "var(--bg-hatch-stripe)" : "var(--bg-dark)")}
              maskColor="var(--overlay)"
              style={{ backgroundColor: "var(--bg-card)", borderRadius: 16, width: 160, height: 100 }}
            />
            )}
          </ReactFlow>
          <Legend />
        </div>
        {panel && !narrow && (
          <aside
            aria-labelledby={titleId}
            className="max-h-[70vh] w-full shrink-0 overflow-y-auto rounded-card bg-bg-card p-md md:w-80"
          >
            {panel}
          </aside>
        )}
      </div>
      {panel && narrow && (
        <Dialog onClose={() => setSelectedId(null)} labelledBy={titleId}>
          {panel}
        </Dialog>
      )}
      {viewer && <CodeViewerDialog target={viewer} onClose={() => setViewer(null)} />}
    </div>
  );
}

export default function GraphCanvas(props: GraphCanvasProps) {
  return (
    <ReactFlowProvider>
      <Inner {...props} />
    </ReactFlowProvider>
  );
}
