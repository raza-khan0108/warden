"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { API } from "../../../../lib/api";
import {
  formatTime,
  isActiveJob,
  type IndexStatus,
  type JobOut,
  type JobStatus,
  type JobSummary,
  type OrgRole,
  type RepoOut,
} from "../../../../lib/repos";
import { DarkHeader } from "../../../../components/DarkHeader";
import { Panel } from "../../../../components/Panel";
import { ListRow } from "../../../../components/ListRow";
import { EmptyRow } from "../../../../components/EmptyRow";
import { Pill, type PillVariant } from "../../../../components/Pill";
import { Button, ButtonLink } from "../../../../components/Button";
import { ConnectRepoDialog } from "../../../../components/ConnectRepoDialog";

const POLL_MS = 3000;

const indexVariant: Record<IndexStatus, PillVariant> = {
  pending: "pending",
  indexing: "pending",
  ready: "active",
  failed: "failed",
};
const jobVariant: Record<JobStatus, PillVariant> = {
  queued: "pending",
  running: "pending",
  completed: "active",
  failed: "failed",
};

function JobLine({ job }: { job: JobSummary }) {
  return (
    <div className="flex w-full flex-col gap-xs text-sm text-muted">
      <span>
        <span className="font-bold text-ink">{job.kind}</span> job · {job.status} · attempts{" "}
        {job.attempts}
        {job.finished_at && <> · finished {formatTime(job.finished_at)}</>}
      </span>
      {job.error && <span className="break-words text-danger">{job.error}</span>}
    </div>
  );
}

export default function ReposPage({ params }: { params: { orgId: string } }) {
  const { orgId } = params;
  const base = `${API}/orgs/${orgId}`;
  const [role, setRole] = useState<OrgRole | null>(null);
  const [orgName, setOrgName] = useState<string | null>(null);
  const [repos, setRepos] = useState<RepoOut[] | null>(null);
  const [jobs, setJobs] = useState<JobOut[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [signedOut, setSignedOut] = useState(false);
  const [notConnected, setNotConnected] = useState(false);
  const [dialogOpen, setDialogOpen] = useState(false);
  const [highlightId, setHighlightId] = useState<string | null>(null);
  const [rowErrors, setRowErrors] = useState<Record<string, string>>({});
  const [busy, setBusy] = useState<Record<string, boolean>>({});
  const hl = useRef<ReturnType<typeof setTimeout>>(undefined);

  const load = useCallback(async () => {
    try {
      const [rr, jr] = await Promise.all([
        fetch(`${base}/repos`, { credentials: "include" }),
        fetch(`${base}/jobs?limit=20`, { credentials: "include" }),
      ]);
      if (rr.status === 401 || jr.status === 401) {
        setSignedOut(true);
        return;
      }
      if (rr.status === 409) {
        setNotConnected(true);
        setRepos([]);
      } else if (!rr.ok) throw new Error(`Request failed (${rr.status})`);
      else setRepos(await rr.json());
      if (jr.ok) setJobs(await jr.json());
      setError(null);
    } catch (e) {
      setError((e as Error).message);
    }
  }, [base]);

  useEffect(() => {
    let live = true;
    fetch(`${API}/orgs`, { credentials: "include" })
      .then(async (r) => {
        if (r.status === 401) {
          if (live) setSignedOut(true);
          return;
        }
        if (!r.ok) return;
        const orgs: { id: string | number; name: string; role: OrgRole }[] = await r.json();
        const org = orgs.find((o) => String(o.id) === orgId);
        if (live && org) {
          setRole(org.role);
          setOrgName(org.name);
        }
      })
      .catch(() => {});
    load();
    return () => {
      live = false;
      clearTimeout(hl.current);
    };
  }, [orgId, load]);

  const shouldPoll =
    !signedOut &&
    ((repos?.some((r) => r.index_status === "indexing") ?? false) || jobs.some(isActiveJob));

  useEffect(() => {
    if (!shouldPoll) return;
    const t = setInterval(() => {
      if (typeof document !== "undefined" && document.hidden) return;
      load();
    }, POLL_MS);
    return () => clearInterval(t);
  }, [shouldPoll, load]);

  function onConnected(repo: RepoOut) {
    setRepos((prev) => [...(prev ?? []), repo]);
    setHighlightId(repo.id);
    clearTimeout(hl.current);
    hl.current = setTimeout(() => setHighlightId(null), 2000);
    load();
  }

  async function reindex(repo: RepoOut) {
    setRowErrors((p) => ({ ...p, [repo.id]: "" }));
    setBusy((p) => ({ ...p, [repo.id]: true }));
    try {
      const r = await fetch(`${base}/repos/${repo.id}/ingest`, {
        method: "POST",
        credentials: "include",
      });
      if (r.status === 202) await load();
      else if (r.status === 409) setRowErrors((p) => ({ ...p, [repo.id]: "Indexing is already running." }));
      else setRowErrors((p) => ({ ...p, [repo.id]: `Could not start indexing (${r.status}).` }));
    } catch {
      setRowErrors((p) => ({ ...p, [repo.id]: "Could not reach the server." }));
    } finally {
      setBusy((p) => ({ ...p, [repo.id]: false }));
    }
  }

  const isOwner = role === "owner";
  const ready = !signedOut && repos !== null;

  return (
    <main className="flex min-h-screen w-full flex-col bg-bg-dark">
      <DarkHeader
        title="Repositories"
        subtitle={orgName ?? undefined}
        meta={
          <a href="/orgs" className="font-bold text-light underline">
            ← Organizations
          </a>
        }
        badge={repos ? repos.length : undefined}
        action={
          ready && isOwner && !notConnected && (
            <div className="hidden md:block">
              <Button type="button" onClick={() => setDialogOpen(true)}>
                <span aria-hidden className="mr-xs text-lg leading-none">
                  +
                </span>
                Connect repo
              </Button>
            </div>
          )
        }
      />
      <Panel>
        {signedOut && (
          <div className="flex flex-col items-start gap-md">
            <p>Sign in to see your repositories.</p>
            <ButtonLink href={`${API}/auth/github/login`}>Sign in with GitHub</ButtonLink>
          </div>
        )}
        {error && <p className="text-danger">Could not load repositories: {error}</p>}
        {!repos && !error && !signedOut && <p>Loading...</p>}

        {ready && isOwner && !notConnected && repos.length > 0 && (
          <div className="md:hidden">
            <Button type="button" onClick={() => setDialogOpen(true)} className="w-full">
              Connect repo
            </Button>
          </div>
        )}

        {notConnected && (
          <div className="flex flex-col items-center gap-md py-xl text-center">
            <EmptyRow label="GitHub not connected" />
            <p className="max-w-sm text-sm text-muted">
              Install the GitHub App so Warden can index this organization&apos;s repositories.
            </p>
            {isOwner && (
              <ButtonLink href={`${API}/orgs/${orgId}/github/install`}>Install GitHub App</ButtonLink>
            )}
          </div>
        )}

        {repos && repos.length === 0 && !notConnected && (
          <div className="flex flex-col items-center gap-md py-xl text-center">
            <EmptyRow label="No repositories yet" />
            {isOwner && (
              <Button type="button" onClick={() => setDialogOpen(true)}>
                Connect your first repo
              </Button>
            )}
          </div>
        )}

        {repos && repos.length > 0 && (
          <>
            <h2 className="text-xl font-bold tracking-tight">Connected repositories</h2>
            <ul className="grid grid-cols-1 gap-md md:grid-cols-2 xl:grid-cols-3">
              {repos.map((repo) => (
                <li key={repo.id}>
                  <ListRow
                    title={repo.full_name}
                    subtitle={`Branch ${repo.default_branch}`}
                    accent={repo.full_name.split("/").pop()?.charAt(0).toUpperCase()}
                    highlight={highlightId === repo.id}
                    trailing={
                      <>
                        <Pill variant={indexVariant[repo.index_status]}>{repo.index_status}</Pill>
                        <span className="text-sm text-muted">
                          {repo.last_indexed_sha ? (
                            <code>{repo.last_indexed_sha.slice(0, 7)}</code>
                          ) : (
                            "not indexed"
                          )}{" "}
                          · {repo.document_count} docs · {repo.chunk_count} chunks
                        </span>
                        {repo.last_job && <JobLine job={repo.last_job} />}
                        {isOwner && (
                          <Button
                            type="button"
                            className="!px-lg !py-xs text-sm"
                            disabled={busy[repo.id]}
                            aria-label={`Re-index ${repo.full_name}`}
                            onClick={() => reindex(repo)}
                          >
                            Re-index
                          </Button>
                        )}
                        {rowErrors[repo.id] && (
                          <span role="alert" className="w-full text-sm font-bold text-danger">
                            {rowErrors[repo.id]}
                          </span>
                        )}
                      </>
                    }
                  />
                </li>
              ))}
            </ul>
          </>
        )}

        {ready && (
          <section aria-labelledby="jobs-heading" className="flex flex-col gap-md">
            <h2 id="jobs-heading" className="text-xl font-bold tracking-tight">
              Recent jobs
            </h2>
            {jobs.length === 0 ? (
              <EmptyRow label="No jobs yet" />
            ) : (
              <ul className="grid grid-cols-1 gap-sm">
                {jobs.map((j) => (
                  <li
                    key={j.id}
                    data-testid="job-row"
                    className="flex flex-col gap-xs rounded-card bg-bg-card p-lg"
                  >
                    <div className="flex flex-wrap items-center gap-sm">
                      <span className="font-bold tracking-tight">{j.repo_full_name}</span>
                      <Pill variant={jobVariant[j.status]}>{j.status}</Pill>
                    </div>
                    <span className="text-sm text-muted">
                      {j.kind} · attempts {j.attempts} · created {formatTime(j.created_at)}
                      {j.finished_at && <> · finished {formatTime(j.finished_at)}</>}
                    </span>
                    {j.error && <span className="break-words text-sm text-danger">{j.error}</span>}
                  </li>
                ))}
              </ul>
            )}
          </section>
        )}
      </Panel>
      {dialogOpen && (
        <ConnectRepoDialog
          orgId={orgId}
          onClose={() => setDialogOpen(false)}
          onConnected={onConnected}
        />
      )}
    </main>
  );
}
