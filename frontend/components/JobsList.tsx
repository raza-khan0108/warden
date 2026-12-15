"use client";

import { useState } from "react";
import { isActiveJob, type JobOut } from "../lib/repos";
import { formatDuration, jobKindDescription, jobKindLabel, shortRepoName } from "../lib/time";
import { JobStatusPill } from "./StatusPill";
import { RelativeTime } from "./RelativeTime";
import { EmptyRow } from "./EmptyRow";
import { Button } from "./Button";
import { Spinner } from "./Spinner";

export const JOBS_COLLAPSED = 5;

export function JobsList({
  jobs,
  showRepo,
  canRetry,
  retrying,
  onRetry,
}: {
  jobs: JobOut[];
  showRepo: boolean;
  canRetry: boolean;
  retrying: Record<string, boolean>;
  onRetry: (repositoryId: string) => void;
}) {
  const [all, setAll] = useState(false);
  const visible = all ? jobs : jobs.slice(0, JOBS_COLLAPSED);
  return (
    <section aria-labelledby="jobs-heading" className="flex flex-col gap-md">
      <div className="flex items-center justify-between gap-md">
        <h2 id="jobs-heading" className="flex items-center gap-sm text-xl font-bold tracking-tight">
          Recent jobs
          <span className="rounded-pill bg-status-pending px-sm py-xs text-xs font-bold text-status-pending-text">
            {jobs.length}
          </span>
        </h2>
        {jobs.length > JOBS_COLLAPSED && (
          <Button
            type="button"
            size="sm"
            variant="tertiary"
            aria-expanded={all}
            onClick={() => setAll((v) => !v)}
          >
            {all ? "Show fewer" : `Show all ${jobs.length}`}
          </Button>
        )}
      </div>
      {jobs.length === 0 ? (
        <EmptyRow label="No jobs yet" />
      ) : (
        <ul className="grid grid-cols-1 gap-xs">
          {visible.map((j) => {
            const duration = j.status === "completed" || j.status === "failed" ? formatDuration(j.started_at, j.finished_at) : null;
            const active = isActiveJob(j);
            return (
              <li
                key={j.id}
                data-testid="job-row"
                className="flex flex-col gap-sm rounded-card bg-bg-card px-lg py-md"
              >
                <div className="flex flex-wrap items-center gap-x-sm gap-y-xs">
                  <JobStatusPill status={j.status} />
                  <span className="font-bold tracking-tight" title={jobKindDescription(j.kind)}>
                    {jobKindLabel(j.kind)}
                  </span>
                  {showRepo && (
                    <span className="text-sm text-muted" title={j.repo_full_name}>
                      {shortRepoName(j.repo_full_name)}
                    </span>
                  )}
                  <span className="ml-auto flex items-center gap-sm text-sm text-muted">
                    {duration && <span>took {duration}</span>}
                    {j.attempts > 1 && <span>retried {j.attempts}×</span>}
                    <RelativeTime iso={j.finished_at ?? j.created_at} />
                  </span>
                </div>
                {active && (
                  <div className="progress-track" role="progressbar" aria-label={`${jobKindLabel(j.kind)} ${j.status}`} />
                )}
                {j.status === "failed" && (
                  <div className="bg-danger-tint flex flex-wrap items-center justify-between gap-sm rounded-field px-md py-sm">
                    <p className="min-w-0 flex-1 break-words text-sm text-danger">
                      {j.error ?? "The job failed."}
                    </p>
                    {canRetry && (
                      <Button
                        type="button"
                        size="sm"
                        variant="secondary"
                        disabled={retrying[j.repository_id]}
                        aria-label={`Retry ${jobKindLabel(j.kind)} for ${j.repo_full_name}`}
                        onClick={() => onRetry(j.repository_id)}
                      >
                        {retrying[j.repository_id] && <Spinner />}
                        Retry
                      </Button>
                    )}
                  </div>
                )}
              </li>
            );
          })}
        </ul>
      )}
    </section>
  );
}
