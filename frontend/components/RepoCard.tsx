import type { RepoOut } from "../lib/repos";
import { splitRepoName } from "../lib/time";
import { IndexStatusPill } from "./StatusPill";
import { Button, ButtonLink } from "./Button";
import { Spinner } from "./Spinner";

/** Short human summary: "120 docs · 521 chunks · indexed abc1234". */
export function repoSummary(repo: Pick<RepoOut, "document_count" | "chunk_count" | "last_indexed_sha" | "index_status">) {
  if (!repo.last_indexed_sha && repo.document_count === 0 && repo.chunk_count === 0) {
    return repo.index_status === "indexing" ? "Indexing for the first time" : "Not indexed yet";
  }
  const sha = repo.last_indexed_sha ? ` · indexed ${repo.last_indexed_sha.slice(0, 7)}` : "";
  return `${repo.document_count} docs · ${repo.chunk_count} chunks${sha}`;
}

export function RepoCard({
  orgId,
  repo,
  canReindex,
  busy,
  error,
  highlight,
  onReindex,
  canToggleReview = false,
  onToggleReview,
  onReviewPr,
}: {
  orgId: string;
  repo: RepoOut;
  canReindex: boolean;
  busy: boolean;
  error?: string;
  highlight: boolean;
  onReindex: () => void;
  canToggleReview?: boolean;
  onToggleReview?: (next: boolean) => void;
  onReviewPr?: () => void;
}) {
  const { owner, name } = splitRepoName(repo.full_name);
  const working = repo.index_status === "indexing" || repo.last_job?.status === "running" || repo.last_job?.status === "queued";
  const ready = repo.index_status === "ready";
  const failedJob = repo.last_job?.status === "failed" ? repo.last_job : null;
  return (
    <div
      data-testid="repo-card"
      data-highlight={highlight ? "true" : undefined}
      className={
        "flex h-full flex-col gap-md rounded-card bg-bg-card p-lg text-ink outline outline-[3px] outline-offset-2 transition-[outline-color,transform] duration-300 hover:outline-accent motion-safe:hover:-translate-y-0.5 motion-reduce:transition-none " +
        (highlight ? "outline-accent" : "outline-transparent")
      }
    >
      <div className="flex items-start justify-between gap-sm">
        <h3 className="min-w-0 break-words text-lg font-bold leading-tight tracking-tight" title={repo.full_name}>
          {owner && <span className="font-medium text-muted">{owner}/</span>}
          {name}
          <span className="sr-only"> {repo.full_name}</span>
        </h3>
        <span
          title={`Default branch: ${repo.default_branch}`}
          className="shrink-0 rounded-pill bg-bg-hatch px-sm py-xs font-mono text-xs font-bold text-muted"
        >
          {repo.default_branch}
        </span>
      </div>

      <div className="flex flex-col gap-xs">
        <div className="flex flex-wrap items-center gap-sm">
          <IndexStatusPill status={repo.index_status} />
          <span className="text-sm text-muted">{repoSummary(repo)}</span>
        </div>
        {working && (
          <div className="progress-track" role="progressbar" aria-label={`Indexing ${repo.full_name}`} />
        )}
      </div>

      {failedJob?.error && (
        <p className="bg-danger-tint break-words rounded-field px-md py-sm text-sm text-danger">
          <span className="font-bold">Last run failed: </span>
          {failedJob.error}
        </p>
      )}

      {(canToggleReview || onReviewPr) && (
        <div className="flex flex-wrap items-center justify-between gap-sm">
          {canToggleReview ? (
            <label className="flex cursor-pointer items-center gap-xs text-sm font-bold">
              <input
                type="checkbox"
                role="switch"
                checked={!!repo.auto_review_prs}
                onChange={(e) => onToggleReview?.(e.target.checked)}
                aria-label={`Auto-review PRs in ${repo.full_name}`}
                className="h-4 w-4 accent-[var(--accent)]"
              />
              Auto-review PRs
            </label>
          ) : (
            <span className="text-sm text-muted">
              Auto-review {repo.auto_review_prs ? "on" : "off"}
            </span>
          )}
          {onReviewPr && (
            <Button
              size="sm"
              variant="secondary"
              onClick={onReviewPr}
              aria-label={`Review a PR in ${repo.full_name}`}
            >
              Review PR #
            </Button>
          )}
        </div>
      )}

      <div className="mt-auto flex flex-wrap items-center gap-xs border-t border-line pt-md">
        <ButtonLink
          size="sm"
          href={`/orgs/${orgId}/chat?repo=${repo.id}`}
          aria-label={`Chat about ${repo.full_name}`}
        >
          Chat
        </ButtonLink>
        {ready ? (
          <ButtonLink
            size="sm"
            variant="secondary"
            href={`/orgs/${orgId}/repos/${repo.id}/diagram`}
            aria-label={`Diagram for ${repo.full_name}`}
          >
            Diagram
          </ButtonLink>
        ) : (
          <Button
            size="sm"
            variant="secondary"
            disabled
            title="Available once indexing has finished"
            aria-label={`Diagram for ${repo.full_name} (available once indexing has finished)`}
          >
            Diagram
          </Button>
        )}
        {canReindex && (
          <Button
            size="sm"
            variant="tertiary"
            className="ml-auto"
            disabled={busy || working}
            aria-busy={busy || working}
            aria-label={`Re-index ${repo.full_name}`}
            title={working ? "Indexing in progress" : "Re-read the repository and rebuild its index"}
            onClick={onReindex}
          >
            {(busy || working) && <Spinner />}
            {busy || working ? "Indexing" : "Re-index"}
          </Button>
        )}
      </div>
      {error && (
        <span role="alert" className="text-sm font-bold text-danger">
          {error}
        </span>
      )}
    </div>
  );
}
