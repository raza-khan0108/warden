"use client";

import "@xyflow/react/dist/style.css";
import { useCallback, useEffect, useId, useMemo, useRef, useState } from "react";
import { Background, MarkerType, ReactFlow, ReactFlowProvider, useReactFlow, type Edge, type Node } from "@xyflow/react";
import type { ArchOut } from "../../../lib/viewer";
import { Button } from "../../Button";
import { CodeViewerDialog, type ViewerTarget } from "../../CodeViewerDialog";
import { Dialog } from "../../Dialog";
import { EmptyRow } from "../../EmptyRow";
import { Skeleton } from "../../Skeleton";
import { downloadBlob, svgToPng } from "../export";
import { ActorNode, type ActorFlowNode } from "./ActorNode";
import { ArchNode, type ArchFlowNode } from "./ArchNode";
import { ArchPanel, type Link } from "./ArchPanel";
import { LayerNode, type LayerFlowNode } from "./LayerNode";
import { buildArchSvg } from "./export";
import { ACTOR_ID, layerKey, layoutArch, tintFor, validEdges, type Layout } from "./layout";

const nodeTypes = { arch: ArchNode, layer: LayerNode, actor: ActorNode };

const READABLE_ZOOM = 0.62;
const BUSY_EDGES = 18;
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

export type ArchDiagramProps = { arch: ArchOut; orgId: string; repoId: string; repoName?: string; sha: string };

function Legend() {
  return (
    <div
      data-testid="arch-legend"
      className="pointer-events-none absolute bottom-xs left-xs z-10 flex max-w-[calc(100%-1rem)] flex-wrap items-center gap-x-md gap-y-xs rounded-card bg-bg-card px-sm py-xs text-xs text-muted"
    >
      <span className="inline-flex items-center gap-xs">
        <svg width="28" height="6" aria-hidden>
          <line x1="0" y1="3" x2="28" y2="3" stroke="var(--bg-dark)" strokeWidth="2" />
        </svg>
        Direct
      </span>
      <span className="inline-flex items-center gap-xs">
        <svg width="28" height="6" aria-hidden>
          <line x1="0" y1="3" x2="28" y2="3" stroke="var(--bg-dark)" strokeWidth="2" strokeDasharray="4 4" />
        </svg>
        Indirect
      </span>
    </div>
  );
}

function Inner({ arch, orgId, repoId, repoName, sha }: ArchDiagramProps) {
  const rf = useReactFlow();
  const titleId = useId();
  const wrap = useRef<HTMLDivElement>(null);
  const narrow = useIsNarrow();
  const [laid, setLaid] = useState<Layout | null>(null);
  const [layoutErr, setLayoutErr] = useState(false);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [hoverId, setHoverId] = useState<string | null>(null);
  const [viewer, setViewer] = useState<ViewerTarget | null>(null);
  const [status, setStatus] = useState("");

  const edgesIn = useMemo(() => validEdges(arch), [arch]);
  const info = useMemo(() => {
    const m = new Map<string, { name: string; path: string | null; external: boolean }>();
    if (arch.actor) m.set(ACTOR_ID, { name: arch.actor.label, path: null, external: false });
    for (const l of arch.layers) for (const n of l.nodes) m.set(n.id, { name: n.name, path: n.path, external: false });
    for (const n of arch.externals) m.set(n.id, { name: n.name, path: n.path, external: true });
    return m;
  }, [arch]);

  useEffect(() => {
    let live = true;
    setLayoutErr(false);
    setLaid(null);
    layoutArch(arch)
      .then((l) => live && setLaid(l))
      .catch(() => live && setLayoutErr(true));
    return () => {
      live = false;
    };
  }, [arch]);

  // The canvas grows to the diagram at a readable zoom, so the page scrolls instead of the canvas.
  const [canvasH, setCanvasH] = useState<number | null>(null);
  const fit = useCallback(() => {
    if (!laid) return;
    const bs = Object.values(laid.boxes);
    if (!bs.length) return;
    const x1 = Math.min(...bs.map((b) => b.ax));
    const y1 = Math.min(...bs.map((b) => b.ay));
    const x2 = Math.max(...bs.map((b) => b.ax + b.w));
    const y2 = Math.max(...bs.map((b) => b.ay + b.h));
    const el = wrap.current;
    const cw = el?.clientWidth || 800;
    const w = x2 - x1;
    const h = y2 - y1;
    const zoom = Math.min(1.1, Math.max(READABLE_ZOOM, cw / (w * 1.08)));
    setCanvasH(Math.min(2400, Math.max(460, Math.round(h * zoom + 56))));
    const x = w * zoom <= cw ? cw / 2 - (x1 + w / 2) * zoom : 16 - x1 * zoom;
    rf.setViewport({ x, y: 20 - y1 * zoom, zoom }, { duration: reducedMotion() ? 0 : 200 });
  }, [laid, rf]);
  useEffect(() => {
    if (!laid) return;
    const id = requestAnimationFrame(fit);
    return () => cancelAnimationFrame(id);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [laid]);

  const focusId = hoverId ?? selectedId;
  const near = useMemo(() => {
    if (!focusId) return null;
    const s = new Set<string>([focusId]);
    for (const e of edgesIn) {
      if (e.source === focusId) s.add(e.target);
      if (e.target === focusId) s.add(e.source);
    }
    return s;
  }, [focusId, edgesIn]);

  const nodes = useMemo<Node[]>(() => {
    if (!laid) return [];
    const out: Node[] = [];
    const dimBy = (id: string) => !!near && !near.has(id);
    if (arch.actor && laid.boxes[ACTOR_ID]) {
      const b = laid.boxes[ACTOR_ID];
      out.push({
        id: ACTOR_ID,
        type: "actor",
        position: { x: b.x, y: b.y },
        width: b.w,
        height: b.h,
        zIndex: 2,
        draggable: false,
        focusable: true,
        ariaLabel: `Actor ${arch.actor.label}`,
        data: { label: arch.actor.label, dim: dimBy(ACTOR_ID) },
      } as ActorFlowNode);
    }
    arch.layers.forEach((l, i) => {
      const b = laid.boxes[layerKey(l.id)];
      if (!b) return;
      out.push({
        id: layerKey(l.id),
        type: "layer",
        position: { x: b.x, y: b.y },
        width: b.w,
        height: b.h,
        zIndex: 0,
        selectable: false,
        draggable: false,
        focusable: false,
        data: { title: l.title, tint: tintFor(i), dim: !!near && !l.nodes.some((n) => near.has(n.id)) },
      } as LayerFlowNode);
    });
    const add = (id: string, parent: string | undefined) => {
      const b = laid.boxes[id];
      const n = info.get(id);
      if (!b || !n) return;
      const edgeCount = edgesIn.filter((e) => e.source === id || e.target === id).length;
      out.push({
        id,
        type: "arch",
        position: { x: b.x, y: b.y },
        parentId: parent,
        width: b.w,
        height: b.h,
        zIndex: 2,
        draggable: false,
        focusable: true,
        ariaLabel: `${n.name}${n.path ? `, ${n.path}` : ""}, ${edgeCount} connections`,
        data: { name: n.name, path: n.path, external: n.external, dim: dimBy(id), selected: id === selectedId },
      } as ArchFlowNode);
    };
    for (const l of arch.layers) for (const n of l.nodes) add(n.id, layerKey(l.id));
    for (const n of arch.externals) add(n.id, undefined);
    return out;
  }, [laid, arch, info, near, selectedId, edgesIn]);

  const edges = useMemo<Edge[]>(() => {
    if (!laid) return [];
    return edgesIn.map((e) => {
      const hot = !!focusId && (e.source === focusId || e.target === focusId);
      const faded = !!focusId && !hot;
      const color = hot ? "var(--accent)" : "var(--bg-dark)";
      return {
        id: e.id,
        source: e.source,
        target: e.target,
        zIndex: hot ? 3 : 1,
        // Busy diagrams show a label only on the hovered/selected node's edges; all labels stay in the sr-only list.
        label: edgesIn.length <= BUSY_EDGES || hot ? e.label : undefined,
        labelStyle: { fontSize: 11, fontWeight: 700, fill: "var(--text-dark)" },
        labelBgStyle: { fill: "var(--bg-card)" },
        labelBgBorderRadius: 8,
        markerEnd: { type: MarkerType.ArrowClosed, color, width: 14, height: 14 },
        style: {
          stroke: color,
          strokeWidth: hot ? 2.5 : 1.5,
          strokeDasharray: e.style === "dotted" ? "5 5" : undefined,
          opacity: faded ? 0.08 : hot ? 1 : focusId ? 1 : 0.55,
        },
        focusable: false,
        selectable: false,
      } as Edge;
    });
  }, [laid, edgesIn, focusId]);

  const select = useCallback(
    (id: string) => {
      setSelectedId(id);
      const b = laid?.boxes[id];
      if (b) rf.setCenter(b.ax + b.w / 2, b.ay + b.h / 2, { zoom: Math.max(rf.getZoom(), 0.7), duration: reducedMotion() ? 0 : 200 });
    },
    [laid, rf],
  );

  const links = useMemo(() => {
    const incoming: Link[] = [];
    const outgoing: Link[] = [];
    if (selectedId)
      for (const e of edgesIn) {
        if (e.source === selectedId) outgoing.push({ id: e.target, name: info.get(e.target)?.name ?? e.target, label: e.label, style: e.style });
        if (e.target === selectedId) incoming.push({ id: e.source, name: info.get(e.source)?.name ?? e.source, label: e.label, style: e.style });
      }
    return { incoming, outgoing };
  }, [selectedId, edgesIn, info]);

  const selected = selectedId ? info.get(selectedId) : undefined;
  const panel =
    selectedId && selected ? (
      <ArchPanel
        name={selected.name}
        path={selected.path}
        incoming={links.incoming}
        outgoing={links.outgoing}
        onSelect={select}
        onOpenFile={(path) => setViewer({ orgId, repoId, repoName, path, sha, startLine: 1, endLine: 1 })}
        onClose={() => setSelectedId(null)}
        titleId={titleId}
      />
    ) : null;

  function onCanvasKey(e: React.KeyboardEvent) {
    if (e.key === "Escape") {
      setSelectedId(null);
      setHoverId(null);
      return;
    }
    const el = (e.target as HTMLElement).closest<HTMLElement>("[data-id]");
    if (!el) return;
    const id = el.getAttribute("data-id")!;
    if (e.key === "Enter" && info.has(id)) {
      e.preventDefault();
      select(id);
      return;
    }
    const fwd = e.key === "ArrowRight" || e.key === "ArrowDown";
    const back = e.key === "ArrowLeft" || e.key === "ArrowUp";
    if (!fwd && !back) return;
    e.preventDefault();
    const all = Array.from(wrap.current?.querySelectorAll<HTMLElement>(".react-flow__node[tabindex='0']") ?? []);
    all[all.indexOf(el) + (fwd ? 1 : -1)]?.focus();
  }

  const flash = (msg: string) => {
    setStatus(msg);
    setTimeout(() => setStatus(""), 2500);
  };
  const base = `${repoName?.replace("/", "-") ?? "repo"}-architecture`;
  function exportSvg() {
    if (!laid) return;
    downloadBlob(new Blob([buildArchSvg(arch, laid).svg], { type: "image/svg+xml" }), `${base}.svg`);
    flash("SVG downloaded");
  }
  async function exportPng() {
    if (!laid) return;
    try {
      const { svg, width, height } = buildArchSvg(arch, laid);
      downloadBlob(await svgToPng(svg, width, height), `${base}.png`);
      flash("PNG downloaded");
    } catch {
      flash("PNG export failed");
    }
  }

  return (
    <div className="flex flex-col gap-sm">
      <div className="flex flex-wrap items-center gap-xs" role="toolbar" aria-label="Diagram tools">
        <Button type="button" variant="secondary" size="sm" onClick={() => rf.zoomIn({ duration: reducedMotion() ? 0 : 150 })} aria-label="Zoom in">
          +
        </Button>
        <Button type="button" variant="secondary" size="sm" onClick={() => rf.zoomOut({ duration: reducedMotion() ? 0 : 150 })} aria-label="Zoom out">
          -
        </Button>
        <Button type="button" variant="secondary" size="sm" onClick={fit}>
          Fit
        </Button>
        <Button type="button" variant="secondary" size="sm" onClick={exportPng} aria-label="Export PNG">
          PNG
        </Button>
        <Button type="button" variant="secondary" size="sm" onClick={exportSvg} aria-label="Export SVG">
          SVG
        </Button>
        <span role="status" aria-live="polite" className="text-sm text-muted">
          {status}
        </span>
      </div>
      <div className="flex flex-col gap-sm md:flex-row">
        <div
          ref={wrap}
          onKeyDown={onCanvasKey}
          data-testid="arch-canvas"
          style={{ ["--xy-background-color" as string]: "var(--bg-cream)", height: canvasH ?? "75vh" }}
          className="relative min-h-[460px] w-full min-w-0 overflow-hidden rounded-card bg-bg-cream md:w-auto md:flex-1"
        >
          {layoutErr && (
            <p role="alert" className="p-md text-danger">
              Could not lay out the diagram.
            </p>
          )}
          {!laid && !layoutErr && <Skeleton className="absolute inset-0 h-full w-full" />}
          <ReactFlow
            nodes={nodes}
            edges={edges}
            nodeTypes={nodeTypes}
            className="light"
            style={{ backgroundColor: "var(--bg-cream)", ["--xy-background-color" as string]: "var(--bg-cream)" }}
            nodesDraggable={false}
            nodesConnectable={false}
            elementsSelectable={false}
            minZoom={0.1}
            maxZoom={2}
            onNodeMouseEnter={(_, n) => n.type !== "layer" && setHoverId(n.id)}
            onNodeMouseLeave={() => setHoverId(null)}
            onNodeClick={(_, n) => n.type !== "layer" && select(n.id)}
            onPaneClick={() => setSelectedId(null)}
            zoomOnDoubleClick={false}
            aria-label="Architecture diagram. Use Tab or arrow keys to move between components, Enter to open details, Escape to clear."
          >
            <Background color="var(--bg-hatch-stripe)" bgColor="var(--bg-cream)" gap={24} />
          </ReactFlow>
          <Legend />
        </div>
        {panel && !narrow && (
          <aside aria-labelledby={titleId} className="max-h-[75vh] w-full shrink-0 md:sticky md:top-md md:self-start overflow-y-auto rounded-card bg-bg-card p-md md:w-80">
            {panel}
          </aside>
        )}
      </div>
      {panel && narrow && (
        <Dialog onClose={() => setSelectedId(null)} labelledBy={titleId}>
          {panel}
        </Dialog>
      )}
      {/* Text alternative for the connections, also the accessible source of edge labels. */}
      <ul className="sr-only" aria-label="Connections">
        {edgesIn.map((e) => (
          <li key={e.id}>
            {info.get(e.source)?.name} {e.label} {info.get(e.target)?.name} ({e.style === "dotted" ? "indirect" : "direct"})
          </li>
        ))}
      </ul>
      {viewer && <CodeViewerDialog target={viewer} onClose={() => setViewer(null)} />}
    </div>
  );
}

/** Empty arch renders a friendly row; otherwise the React Flow canvas (lazy-loaded by the parent). */
export default function ArchDiagram(props: ArchDiagramProps) {
  if (props.arch.layers.length === 0 && props.arch.externals.length === 0) {
    return <EmptyRow label="Nothing to draw for this repository" />;
  }
  return (
    <ReactFlowProvider>
      <Inner {...props} />
    </ReactFlowProvider>
  );
}
