import type { GraphNodeOut, GraphOut } from "../../lib/viewer";

export const folderNodeId = (folder: string) => `folder:${folder}`;

export type ModelFolder = {
  id: string; // folder:<path>
  folder: string;
  label: string;
  count: number;
  collapsed: boolean;
  files: string[]; // visible file ids inside (empty when collapsed)
};
export type ModelEdge = { id: string; source: string; target: string; count: number };
export type Model = { folders: ModelFolder[]; files: GraphNodeOut[]; edges: ModelEdge[] };

/** Large repos start with every folder collapsed so the first view is ~10 clusters. */
export const LARGE_GRAPH = 40;
export const SEARCH_OPEN_LIMIT = 60;

export function allFolderIds(graph: GraphOut): string[] {
  const ids = new Set<string>();
  for (const f of graph.folders) if (f.id) ids.add(f.id);
  for (const n of graph.nodes) if (n.folder) ids.add(n.folder);
  return Array.from(ids);
}

export function defaultCollapsed(graph: GraphOut): Set<string> {
  return graph.nodes.length > LARGE_GRAPH ? new Set(allFolderIds(graph)) : new Set();
}

export function matchSet(graph: GraphOut, query: string): Set<string> {
  const q = query.trim().toLowerCase();
  const out = new Set<string>();
  if (!q) return out;
  for (const n of graph.nodes) {
    if (n.path.toLowerCase().includes(q) || n.label.toLowerCase().includes(q)) out.add(n.id);
  }
  return out;
}

/** Folders that contain a search match must be open so the match is visible. */
export function effectiveCollapsed(graph: GraphOut, collapsed: Set<string>, matches: Set<string>): Set<string> {
  if (matches.size === 0) return collapsed;
  const out = new Set(collapsed);
  for (const n of graph.nodes) if (matches.has(n.id) && n.folder) out.delete(n.folder);
  // Opening every matching folder of a big repo would bring back the hairball: keep them
  // collapsed (the folder cards show their match count instead).
  if (buildModel(graph, out).files.length > SEARCH_OPEN_LIMIT) return collapsed;
  return out;
}

export function buildModel(graph: GraphOut, collapsed: Set<string>): Model {
  const meta = new Map(graph.folders.map((f) => [f.id, f]));
  const visibleOf = new Map<string, string>();
  const files: GraphNodeOut[] = [];
  const byFolder = new Map<string, string[]>();
  const counts = new Map<string, number>();
  for (const n of graph.nodes) {
    if (n.folder) counts.set(n.folder, (counts.get(n.folder) ?? 0) + 1);
    if (n.folder && collapsed.has(n.folder)) {
      visibleOf.set(n.id, folderNodeId(n.folder));
      continue;
    }
    visibleOf.set(n.id, n.id);
    files.push(n);
    if (n.folder) byFolder.set(n.folder, [...(byFolder.get(n.folder) ?? []), n.id]);
  }
  const folders: ModelFolder[] = Array.from(counts.keys()).map((folder) => {
    const m = meta.get(folder);
    return {
      id: folderNodeId(folder),
      folder,
      label: m?.label ?? (folder.split("/").pop() || folder),
      count: m?.count ?? counts.get(folder) ?? 0,
      collapsed: collapsed.has(folder),
      files: byFolder.get(folder) ?? [],
    };
  });
  const agg = new Map<string, ModelEdge>();
  for (const e of graph.edges) {
    const s = visibleOf.get(e.source);
    const t = visibleOf.get(e.target);
    if (!s || !t || s === t) continue;
    const id = `e:${s}->${t}`;
    const cur = agg.get(id);
    if (cur) cur.count += 1;
    else agg.set(id, { id, source: s, target: t, count: 1 });
  }
  return { folders, files, edges: Array.from(agg.values()) };
}

export function neighborsOf(edges: ModelEdge[], id: string): Set<string> {
  const out = new Set<string>();
  for (const e of edges) {
    if (e.source === id) out.add(e.target);
    else if (e.target === id) out.add(e.source);
  }
  return out;
}

export function importsOf(graph: GraphOut, id: string) {
  const byId = new Map(graph.nodes.map((n) => [n.id, n]));
  const imports: GraphNodeOut[] = [];
  const importedBy: GraphNodeOut[] = [];
  for (const e of graph.edges) {
    if (e.source === id && byId.has(e.target)) imports.push(byId.get(e.target)!);
    if (e.target === id && byId.has(e.source)) importedBy.push(byId.get(e.source)!);
  }
  return { imports, importedBy };
}

/** Language bucket -> token colour class (no new palette). */
export function languageKey(lang: string | null): "python" | "typescript" | "javascript" | "other" {
  const l = (lang ?? "").toLowerCase();
  if (l.startsWith("py")) return "python";
  if (l === "ts" || l.startsWith("typescript") || l === "tsx") return "typescript";
  if (l === "js" || l.startsWith("javascript") || l === "jsx") return "javascript";
  return "other";
}
export const LANG_DOT: Record<ReturnType<typeof languageKey>, string> = {
  python: "bg-chip-blue",
  typescript: "bg-chip-green",
  javascript: "bg-accent",
  other: "bg-muted",
};
export const LANG_LABEL: Record<ReturnType<typeof languageKey>, string> = {
  python: "Python",
  typescript: "TypeScript",
  javascript: "JavaScript",
  other: "Other",
};

/** Mermaid text of what is currently visible. Labels are stripped of characters Mermaid treats as syntax. */
export function buildMermaid(model: Model): string {
  const clean = (s: string) => s.replace(/["[\](){}<>|`#;&\\]/g, " ").replace(/\s+/g, " ").trim() || "file";
  const ids = new Map<string, string>();
  let i = 0;
  const idOf = (k: string) => {
    if (!ids.has(k)) ids.set(k, `n${i++}`);
    return ids.get(k)!;
  };
  const fileById = new Map(model.files.map((f) => [f.id, f]));
  const lines = ["flowchart LR"];
  const inFolder = new Set<string>();
  for (const f of model.folders) {
    if (f.collapsed) {
      lines.push(`  ${idOf(f.id)}["${clean(f.label)} (${f.count} files)"]`);
      continue;
    }
    lines.push(`  subgraph ${idOf(f.id)}["${clean(f.label)}"]`);
    for (const fid of f.files) {
      inFolder.add(fid);
      lines.push(`    ${idOf(fid)}["${clean(fileById.get(fid)?.label ?? fid)}"]`);
    }
    lines.push("  end");
  }
  for (const n of model.files) if (!inFolder.has(n.id)) lines.push(`  ${idOf(n.id)}["${clean(n.label)}"]`);
  for (const e of model.edges) lines.push(`  ${idOf(e.source)} --> ${idOf(e.target)}`);
  return lines.join("\n");
}
