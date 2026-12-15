import type { GraphOut, GraphResponse } from "./viewer";

export const POLL_BASE_MS = 2000;
export const POLL_MAX_MS = 10000;
export const POLL_CAP_MS = 5 * 60 * 1000;

export type GraphView = "loading" | "ready" | "updating" | "failed";

/** Map an API response to what the page should show. */
export function viewFor(r: GraphResponse | null): GraphView {
  if (!r) return "loading";
  if (r.status === "failed") return "failed";
  if (r.status === "ready" && r.graph) return "ready";
  if (r.status === "building" && r.graph) return "updating";
  return "loading";
}

/** Delay before the next poll, or null to stop (not building, or the time cap is hit). */
export function nextPollDelay(status: GraphResponse["status"] | null, elapsedMs: number, attempt: number): number | null {
  if (status !== "building") return null;
  if (elapsedMs >= POLL_CAP_MS) return null;
  return Math.min(POLL_BASE_MS * Math.pow(1.3, Math.max(0, attempt)), POLL_MAX_MS);
}

export function showMoreAvailable(g: GraphOut | null): boolean {
  return !!g && g.truncated && g.can_show_more === true;
}

export function truncationText(g: GraphOut): string {
  return `Showing ${g.nodes.length} of ${g.total_modules} modules`;
}

export function failureText(r: GraphResponse): string {
  return r.error?.trim() || "Building the diagram failed.";
}

export const UPDATING_NOTE = "Updating for a newer commit. Showing the previous graph.";
export const TIMEOUT_TEXT = "The diagram is taking longer than expected.";
