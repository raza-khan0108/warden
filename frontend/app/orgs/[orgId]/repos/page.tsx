"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { API, apiFetch } from "../../../../lib/api";
import { isActiveJob, type JobOut, type OrgRole, type RepoOut } from "../../../../lib/repos";
import { DarkHeader } from "../../../../components/DarkHeader";
import { Panel } from "../../../../components/Panel";
import { EmptyRow } from "../../../../components/EmptyRow";
import { Button, ButtonLink } from "../../../../components/Button";
import { ConnectRepoDialog } from "../../../../components/ConnectRepoDialog";
import { RepoCard } from "../../../../components/RepoCard";
import { JobsList } from "../../../../components/JobsList";
import { Skeleton } from "../../../../components/Skeleton";

const POLL_MS = 3000;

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
        apiFetch(`${base}/repos`, { credentials: "include" }),
        apiFetch(`${base}/jobs?limit=20`, { credentials: "include" }),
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
    apiFetch(`${API}/orgs`, { credentials: "include" })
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

  async function reindex(repoId: string) {
    const repo = { id: repoId };
    setRowErrors((p) => ({ ...p, [repo.id]: "" }));
    setBusy((p) => ({ ...p, [repo.id]: true }));
    try {
      const r = await apiFetch(`${base}/repos/${repo.id}/ingest`, {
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
          ready &&
          !notConnected && (
            <div className="flex items-center gap-sm">
              <ButtonLink href={`/orgs/${orgId}/chat`} variant="ghost">
                Chat
              </ButtonLink>
              {isOwner && (
                <div className="hidden md:block">
                  <Button type="button" onClick={() => setDialogOpen(true)}>
                    <span aria-hidden className="text-lg leading-none">
                      +
                    </span>
                    Connect repo
                  </Button>
                </div>
              )}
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
        {!repos && !error && !signedOut && (
          <div role="status" aria-label="Loading repositories" className="grid grid-cols-1 gap-md md:grid-cols-2 xl:grid-cols-3">
            <Skeleton className="h-40" />
            <Skeleton className="hidden h-40 md:block" />
            <Skeleton className="hidden h-40 xl:block" />
          </div>
        )}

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
                  <RepoCard
                    orgId={orgId}
                    repo={repo}
                    canReindex={isOwner}
                    busy={!!busy[repo.id]}
                    error={rowErrors[repo.id]}
                    highlight={highlightId === repo.id}
                    onReindex={() => reindex(repo.id)}
                  />
                </li>
              ))}
              {isOwner && (
                <li>
                  <button
                    type="button"
                    onClick={() => setDialogOpen(true)}
                    className="flex h-full min-h-32 w-full flex-col items-center justify-center gap-xs rounded-card border-2 border-dashed border-ink/40 p-lg text-sm font-bold text-ink hover:border-accent hover:text-accent"
                  >
                    <span aria-hidden className="text-2xl leading-none">
                      +
                    </span>
                    Connect another repo
                  </button>
                </li>
              )}
            </ul>
          </>
        )}

        {ready && (
          <JobsList
            jobs={jobs}
            showRepo={(repos?.length ?? 0) > 1}
            canRetry={isOwner}
            retrying={busy}
            onRetry={reindex}
          />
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
