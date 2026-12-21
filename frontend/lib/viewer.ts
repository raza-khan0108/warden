import { API, apiFetch } from "./api";

export type FileOut = {
  path: string;
  sha: string;
  content: string;
  language: string | null;
  line_count: number;
  stale: boolean;
  repo: string;
};

export type BlameRange = {
  start_line: number;
  end_line: number;
  author: string;
  login: string | null;
  date: string;
  commit_sha: string;
  message_summary: string;
};

export type BlameOut = { path: string; sha: string; ranges: BlameRange[]; cached: boolean };

export type GraphDefinition = { name: string; kind: string; start_line: number; end_line: number };
export type GraphNodeOut = {
  id: string;
  path: string;
  label: string;
  folder: string;
  language: string | null;
  in_degree: number;
  out_degree: number;
  definitions: GraphDefinition[];
};
export type GraphEdgeOut = { source: string; target: string };
export type GraphFolderOut = { id: string; label: string; count: number };
export type GraphOut = {
  sha: string;
  truncated: boolean;
  total_modules: number;
  total_edges: number;
  limit?: number;
  max_limit?: number;
  can_show_more?: boolean;
  nodes: GraphNodeOut[];
  edges: GraphEdgeOut[];
  folders: GraphFolderOut[];
};

export type ArchNodeOut = { id: string; name: string; path: string | null };
export type ArchLayerOut = { id: string; title: string; nodes: ArchNodeOut[] };
export type ArchEdgeOut = { source: string; target: string; label: string; style: "solid" | "dotted" };
/** Layered architecture diagram. An edge source may be the reserved id "actor" when `actor` is set. */
export type ArchOut = {
  actor: { label: string } | null;
  layers: ArchLayerOut[];
  externals: ArchNodeOut[];
  edges: ArchEdgeOut[];
};

export type OverviewOut = {
  arch: ArchOut;
  source: "ai" | "fallback";
  provider: string | null;
  model: string | null;
  cached: boolean;
  sha: string;
  message: string | null;
};

export type ViewerErrorKind =
  | "signed_out"
  | "not_found"
  | "conflict"
  | "private"
  | "budget"
  | "upstream"
  | "other";

export class ViewerError extends Error {
  constructor(
    public kind: ViewerErrorKind,
    public status: number,
    message: string,
  ) {
    super(message);
    this.name = "ViewerError";
  }
}

function kindFor(status: number): ViewerErrorKind {
  if (status === 401 || status === 403) return "signed_out";
  if (status === 404) return "not_found";
  if (status === 409) return "conflict";
  if (status === 429) return "budget";
  if (status === 502 || status === 503) return "upstream";
  return "other";
}

async function getJson<T>(
  url: string,
  signal?: AbortSignal,
  init?: RequestInit,
  kindOverride?: Partial<Record<number, ViewerErrorKind>>,
): Promise<T> {
  let res: Response;
  try {
    res = await apiFetch(url, { credentials: "include", signal, ...init });
  } catch (e) {
    if ((e as Error).name === "AbortError") throw e;
    throw new ViewerError("other", 0, "Could not reach the server.");
  }
  if (!res.ok) {
    let detail = `Request failed (${res.status})`;
    try {
      const j = await res.json();
      if (typeof j?.detail === "string") detail = j.detail;
    } catch {
      /* ignore */
    }
    throw new ViewerError(kindOverride?.[res.status] ?? kindFor(res.status), res.status, detail);
  }
  return (await res.json()) as T;
}

const q = (path: string, sha: string) =>
  `path=${encodeURIComponent(path)}&sha=${encodeURIComponent(sha)}`;

export const fetchFile = (orgId: string, repoId: string, path: string, sha: string, signal?: AbortSignal) =>
  getJson<FileOut>(`${API}/orgs/${orgId}/repos/${repoId}/file?${q(path, sha)}`, signal);

export const fetchBlame = (orgId: string, repoId: string, path: string, sha: string, signal?: AbortSignal) =>
  getJson<BlameOut>(`${API}/orgs/${orgId}/repos/${repoId}/blame?${q(path, sha)}`, signal);

export type GraphStatus = "building" | "ready" | "failed";
export type GraphResponse = {
  status: GraphStatus;
  stale: boolean;
  sha: string;
  graph_sha: string | null;
  graph: GraphOut | null;
  error: string | null;
  default_limit: number;
  max_limit: number;
};

export const fetchGraph = (
  orgId: string,
  repoId: string,
  opts: { limit?: number; retry?: boolean } = {},
  signal?: AbortSignal,
) => {
  const qs = new URLSearchParams();
  if (opts.limit !== undefined) qs.set("limit", String(opts.limit));
  if (opts.retry) qs.set("retry", "true");
  const s = qs.toString();
  return getJson<GraphResponse>(`${API}/orgs/${orgId}/repos/${repoId}/graph${s ? `?${s}` : ""}`, signal);
};

/** POST; 409 means the repo is private and no allowed provider exists, so it maps to "private". */
export const fetchOverview = (orgId: string, repoId: string, signal?: AbortSignal) =>
  getJson<OverviewOut>(`${API}/orgs/${orgId}/repos/${repoId}/diagram/overview`, signal, { method: "POST" }, {
    409: "private",
  });
