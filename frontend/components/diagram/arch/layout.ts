import type { ArchOut } from "../../../lib/viewer";

export const NODE_W = 240;
export const NODE_H = 64;
export const ACTOR_SIZE = 84;
export const ACTOR_ID = "actor";
export const layerKey = (id: string) => `layer:${id}`;

/** Layer tints come from existing tokens only, cycled by layer index. */
export const LAYER_TINTS = ["--chip-blue", "--chip-green", "--bg-panel", "--status-pending-bg", "--bg-hatch"];
export const tintFor = (i: number) => `var(${LAYER_TINTS[i % LAYER_TINTS.length]})`;

export type Box = { x: number; y: number; ax: number; ay: number; w: number; h: number; parent?: string };
export type Layout = { boxes: Record<string, Box>; width: number; height: number };

type ElkNode = {
  id: string;
  x?: number;
  y?: number;
  width?: number;
  height?: number;
  layoutOptions?: Record<string, string>;
  children?: ElkNode[];
  edges?: { id: string; sources: string[]; targets: string[] }[];
};

export const edgeId = (i: number) => `e${i}`;

/** Edges whose endpoints exist (the backend validates, this keeps the canvas safe regardless). */
export function validEdges(arch: ArchOut) {
  const ids = new Set<string>();
  if (arch.actor) ids.add(ACTOR_ID);
  for (const l of arch.layers) for (const n of l.nodes) ids.add(n.id);
  for (const n of arch.externals) ids.add(n.id);
  return arch.edges
    .map((e, i) => ({ ...e, id: edgeId(i) }))
    .filter((e) => ids.has(e.source) && ids.has(e.target) && e.source !== e.target);
}

const PAD = { top: 48, side: 20, bottom: 20 };
const GAP = 24;
const MAX_COLS = 4;

/**
 * Layers are fixed-size boxes: their nodes sit in a grid (at most MAX_COLS per row) so a wide layer
 * stays compact. ELK only places the layer boxes (plus the actor and externals) top to bottom, on
 * edges aggregated between layers; React Flow draws the node-to-node edges itself.
 */
export async function layoutArch(arch: ArchOut): Promise<Layout> {
  const { default: ELK } = await import("elkjs/lib/elk.bundled.js");
  const elk = new ELK();
  const owner = new Map<string, string>();
  const children: ElkNode[] = [];
  const grids: Record<string, { cols: number; ids: string[] }> = {};
  // Partitions pin the vertical order: actor first, layers as given, externals last.
  const last = arch.layers.length + 1;
  if (arch.actor) {
    owner.set(ACTOR_ID, ACTOR_ID);
    children.push({ id: ACTOR_ID, width: ACTOR_SIZE, height: ACTOR_SIZE, layoutOptions: { "elk.partitioning.partition": "0" } });
  }
  arch.layers.forEach((l, i) => {
    const key = layerKey(l.id);
    const cols = Math.max(1, Math.min(MAX_COLS, l.nodes.length));
    const rows = Math.max(1, Math.ceil(l.nodes.length / cols));
    grids[key] = { cols, ids: l.nodes.map((n) => n.id) };
    for (const n of l.nodes) owner.set(n.id, key);
    children.push({
      id: key,
      width: PAD.side * 2 + cols * NODE_W + (cols - 1) * GAP,
      height: PAD.top + PAD.bottom + rows * NODE_H + (rows - 1) * GAP,
      layoutOptions: { "elk.partitioning.partition": String(i + 1) },
    });
  });
  for (const n of arch.externals) {
    owner.set(n.id, n.id);
    children.push({ id: n.id, width: NODE_W, height: NODE_H, layoutOptions: { "elk.partitioning.partition": String(last) } });
  }
  const seen = new Set<string>();
  const edges: { id: string; sources: string[]; targets: string[] }[] = [];
  for (const e of validEdges(arch)) {
    const a = owner.get(e.source);
    const b = owner.get(e.target);
    if (!a || !b || a === b || seen.has(`${a}>${b}`)) continue;
    seen.add(`${a}>${b}`);
    edges.push({ id: `l${edges.length}`, sources: [a], targets: [b] });
  }
  const root: ElkNode = {
    id: "root",
    layoutOptions: {
      "elk.algorithm": "layered",
      "elk.direction": "DOWN",
      "elk.partitioning.activate": "true",
      "elk.spacing.nodeNode": "48",
      "elk.layered.spacing.nodeNodeBetweenLayers": "84",
      "elk.layered.spacing.edgeNodeBetweenLayers": "32",
    },
    children,
    edges,
  };
  const res = (await elk.layout(root as never)) as unknown as ElkNode;
  const boxes: Record<string, Box> = {};
  const walk = (n: ElkNode, px: number, py: number, parent?: string) => {
    for (const c of n.children ?? []) {
      const x = c.x ?? 0;
      const y = c.y ?? 0;
      boxes[c.id] = { x, y, ax: px + x, ay: py + y, w: c.width ?? NODE_W, h: c.height ?? NODE_H, parent };
      walk(c, px + x, py + y, c.id);
    }
  };
  walk(res, 0, 0);
  for (const [key, g] of Object.entries(grids)) {
    const parent = boxes[key];
    if (!parent) continue;
    g.ids.forEach((id, i) => {
      const x = PAD.side + (i % g.cols) * (NODE_W + GAP);
      const y = PAD.top + Math.floor(i / g.cols) * (NODE_H + GAP);
      boxes[id] = { x, y, ax: parent.ax + x, ay: parent.ay + y, w: NODE_W, h: NODE_H, parent: key };
    });
  }
  return { boxes, width: (res.width as number) ?? 0, height: (res.height as number) ?? 0 };
}
