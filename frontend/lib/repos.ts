export type JobKind = "full" | "incremental" | "issues";
export type JobStatus = "queued" | "running" | "completed" | "failed";
export type IndexStatus = "pending" | "indexing" | "ready" | "failed";

export type JobSummary = {
  id: string;
  kind: JobKind;
  status: JobStatus;
  error: string | null;
  attempts: number;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
};

export type RepoOut = {
  id: string;
  github_repo_id: number;
  full_name: string;
  default_branch: string;
  index_status: IndexStatus;
  last_indexed_sha: string | null;
  auto_review_prs?: boolean;
  source?: "installation" | "public_url";
  document_count: number;
  chunk_count: number;
  last_job: JobSummary | null;
  created_at: string;
};

export type JobOut = JobSummary & {
  repository_id: string;
  repo_full_name: string;
  payload: Record<string, unknown>;
};

export type GithubRepo = {
  github_repo_id: number;
  full_name: string;
  default_branch: string;
  private: boolean;
  connected: boolean;
};

export type OrgRole = "owner" | "member";

export function isActiveJob(j: { status: JobStatus }): boolean {
  return j.status === "queued" || j.status === "running";
}

export function formatTime(iso: string | null): string {
  if (!iso) return "-";
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? iso : d.toLocaleString();
}
