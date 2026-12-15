import type { Model } from "./model";

export const FILE_W = 190;
export const FILE_H = 40;
export const COLLAPSED_W = 240;
export const COLLAPSED_H = 84;

/** Width grows with the label so names are not cut off (full name is also in the title attribute). */
export const fileWidth = (label: string) => Math.min(Math.max(label.length * 8 + 64, FILE_W), 320);
export const folderWidth = (label: string) => Math.min(Math.max(label.length * 10 + 80, COLLAPSED_W), 340);

export type Box = {
  /** position relative to the parent (what React Flow wants) */
  x: number;
  y: number;
  /** absolute position (for export, keyboard navigation, centering) */
  ax: number;
  ay: number;
  w: number;
  h: number;
  parent?: string;
};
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

/** ELK layered, left-to-right; folders are compound nodes. Runs once per expand/collapse, never on pan. */
export async function layoutModel(model: Model): Promise<Layout> {
  const { default: ELK } = await import("elkjs/lib/elk.bundled.js");
  const elk = new ELK();
  const labelOf = new Map(model.files.map((n) => [n.id, n.label]));
  const inFolder = new Set<string>();
  const children: ElkNode[] = [];
  for (const f of model.folders) {
    if (f.collapsed) {
      children.push({ id: f.id, width: folderWidth(f.label), height: COLLAPSED_H });
      continue;
    }
    for (const id of f.files) inFolder.add(id);
    children.push({
      id: f.id,
      layoutOptions: {
        "elk.algorithm": "layered",
        "elk.direction": "RIGHT",
        "elk.padding": "[top=44,left=16,bottom=16,right=16]",
        "elk.spacing.nodeNode": "14",
        "elk.layered.spacing.nodeNodeBetweenLayers": "40",
      },
      children: f.files.map((id) => ({ id, width: fileWidth(labelOf.get(id) ?? id), height: FILE_H })),
    });
  }
  for (const n of model.files) if (!inFolder.has(n.id)) children.push({ id: n.id, width: fileWidth(n.label), height: FILE_H });
  const root: ElkNode = {
    id: "root",
    layoutOptions: {
      "elk.algorithm": "layered",
      "elk.direction": "RIGHT",
      // Without expanded folders there is nothing to nest, so let ELK pack components to the aspect ratio.
      ...(model.folders.some((f) => !f.collapsed) ? { "elk.hierarchyHandling": "INCLUDE_CHILDREN" } : {}),
      "elk.separateConnectedComponents": "true",
      "elk.spacing.nodeNode": "28",
      "elk.layered.spacing.nodeNodeBetweenLayers": "80",
      "elk.spacing.componentComponent": "40",
      // Wrap long single-layer columns so the overview uses the width instead of one tall column.
      "elk.layered.wrapping.strategy": "MULTI_EDGE",
      "elk.aspectRatio": typeof window !== "undefined" && window.innerWidth < 768 ? "0.55" : "1.9",
    },
    children,
    edges: model.edges.map((e) => ({ id: e.id, sources: [e.source], targets: [e.target] })),
  };
  const res = (await elk.layout(root as never)) as unknown as ElkNode;
  const boxes: Record<string, Box> = {};
  const walk = (n: ElkNode, px: number, py: number, parent?: string) => {
    for (const c of n.children ?? []) {
      const x = c.x ?? 0;
      const y = c.y ?? 0;
      boxes[c.id] = { x, y, ax: px + x, ay: py + y, w: c.width ?? FILE_W, h: c.height ?? FILE_H, parent };
      walk(c, px + x, py + y, c.id);
    }
  };
  walk(res, 0, 0);
  return { boxes, width: (res.width as number) ?? 0, height: (res.height as number) ?? 0 };
}
