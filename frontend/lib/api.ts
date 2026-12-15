export const API = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";

/** fetch wrapper: a 401 from the API means the session is gone, so send the user to "/". */
export async function apiFetch(input: RequestInfo | URL, init?: RequestInit): Promise<Response> {
  const res = await fetch(input, init);
  if (res && res.status === 401 && typeof window !== "undefined") {
    window.location.assign("/");
  }
  return res;
}

export type Severity = "high" | "medium" | "low";

export type Finding = {
  severity: Severity;
  category: string;
  path: string;
  line: number | null;
  title: string;
  detail: string;
};

export type PrReviewStatus =
  | "queued"
  | "running"
  | "awaiting_approval"
  | "posted"
  | "rejected"
  | "superseded"
  | "skipped"
  | "failed";

export type PrReviewOut = {
  id: string;
  repository_id: string;
  pr_number: number;
  head_sha: string;
  status: PrReviewStatus;
  trigger: "webhook" | "manual";
  agent_run_id: string | null;
  tool_call_id: string | null;
  findings: Finding[];
  skip_reason: string | null;
  created_at: string;
  updated_at: string;
};

export type ToolCallOut = {
  id: string;
  tool: string;
  risk: string;
  status: string;
  args: Record<string, unknown>;
  result: Record<string, unknown> | null;
  error: string | null;
  repository_id: string | null;
  agent_run_id: string | null;
  requested_by: string | null;
  created_at: string;
  expires_at: string | null;
  decided_at: string | null;
  executed_at: string | null;
  decision: "approve" | "reject" | null;
  decided_by: string | null;
  decision_reason: string | null;
};

export type ApprovalContext = {
  tool_call_id: string;
  repo_full_name: string | null;
  pr_number: number | null;
  pr_url: string | null;
  comment_body: string | null;
  review: PrReviewOut | null;
  diff: string | null;
  diff_source: "stored" | "unavailable";
  diff_truncated: boolean;
};
