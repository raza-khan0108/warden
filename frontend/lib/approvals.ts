import type { Finding, Severity, ToolCallOut } from "./api";

export const PENDING = "pending_approval";

export function isPending(c: Pick<ToolCallOut, "status">): boolean {
  return c.status === PENDING;
}

const RANK: Record<Severity, number> = { low: 1, medium: 2, high: 3 };

/** Highest severity among findings, or null when there are none. */
export function maxSeverity(findings: Pick<Finding, "severity">[] | null | undefined): Severity | null {
  let best: Severity | null = null;
  for (const f of findings ?? []) {
    if (RANK[f.severity] && (best === null || RANK[f.severity] > RANK[best])) best = f.severity;
  }
  return best;
}

export function callRepo(c: ToolCallOut): string | null {
  return typeof c.args.repo === "string" ? c.args.repo : null;
}

export function callNumber(c: ToolCallOut): number | null {
  return typeof c.args.number === "number" ? c.args.number : null;
}

export function callBody(c: ToolCallOut): string | null {
  return typeof c.args.body === "string" ? c.args.body : null;
}

/** "Comment on owner/repo#12" for PR comments; a readable fallback for other tools. */
export function callTitle(c: ToolCallOut): string {
  const repo = callRepo(c);
  const n = callNumber(c);
  if (c.tool === "post_pr_comment") return `Comment on ${repo ?? "unknown repo"}${n !== null ? `#${n}` : ""}`;
  if (c.tool === "create_issue") return `Create issue in ${repo ?? "unknown repo"}`;
  return `${c.tool.replace(/_/g, " ")}${repo ? ` in ${repo}` : ""}`;
}

export const SEVERITY_LABEL: Record<Severity, string> = { high: "High", medium: "Medium", low: "Low" };
