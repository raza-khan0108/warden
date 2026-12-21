"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { API, apiFetch } from "../../lib/api";
import { takePendingRepo } from "../../lib/pendingRepo";
import { parseRepoUrl } from "../../lib/repoUrl";
import type { RepoOut } from "../../lib/repos";
import { DarkHeader } from "../../components/DarkHeader";
import { Panel } from "../../components/Panel";
import { EmptyRow } from "../../components/EmptyRow";
import { Button, ButtonLink } from "../../components/Button";
import { RepoCard } from "../../components/RepoCard";
import { RepoUrlForm } from "../../components/RepoUrlForm";
import { RepoGridSkeleton } from "../../components/RepoGridSkeleton";
import { Spinner } from "../../components/Spinner";

const POLL_MS = 3000;
const EXAMPLES = ["pallets/click", "sindresorhus/slash"];

function submitError(status: number, detail?: string): string {
  if (status === 422) return detail || "That link could not be used.";
  if (status === 429) return detail || "You have reached the repository limit. Remove one to add another.";
  return `Could not add the repository (${status}).`;
}

export default function HomePage() {
  const [orgId, setOrgId] = useState<string | null>(null);
  const [repos, setRepos] = useState<RepoOut[] | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [pending, setPending] = useState<string | null>(null); // full_name of optimistic card
  const [formError, setFormError] = useState<string | null>(null);
  const [highlightId, setHighlightId] = useState<string | null>(null);
  const [busy, setBusy] = useState<Record<string, boolean>>({});
  const [rowErrors, setRowErrors] = useState<Record<string, string>>({});
  const hl = useRef<ReturnType<typeof setTimeout>>(undefined);
  const submitting = useRef(false);

  const loadRepos = useCallback(async (id: string) => {
    try {
      const r = await apiFetch(`${API}/orgs/${id}/repos`, { credentials: "include" });
      if (r.status === 409) {
        setRepos([]);
        return [] as RepoOut[];
      }
      if (!r.ok) throw new Error(`Request failed (${r.status})`);
      const list: RepoOut[] = await r.json();
      setRepos(list);
      setLoadError(null);
      return list;
    } catch (e) {
      setLoadError((e as Error).message);
      return null;
    }
  }, []);

  function flash(id: string) {
    setHighlightId(id);
    clearTimeout(hl.current);
    hl.current = setTimeout(() => setHighlightId(null), 2000);
  }

  const addRepo = useCallback(
    async (id: string, url: string, fullName: string) => {
      if (submitting.current) return;
      submitting.current = true;
      setFormError(null);
      setPending(fullName);
      try {
        const r = await apiFetch(`${API}/orgs/${id}/repos/from-url`, {
          method: "POST",
          credentials: "include",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ url }),
        });
        if (r.status === 201) {
          const body = (await r.json()) as { repo: RepoOut };
          setRepos((prev) => [body.repo, ...(prev ?? []).filter((x) => x.id !== body.repo.id)]);
          flash(body.repo.id);
        } else if (r.status === 409) {
          const list = await loadRepos(id);
          const existing = list?.find((x) => x.full_name.toLowerCase() === fullName.toLowerCase());
          if (existing) flash(existing.id);
          setFormError(`${fullName} is already connected.`);
        } else {
          let detail: string | undefined;
          try {
            detail = ((await r.json()) as { detail?: string }).detail;
          } catch {
            /* no body */
          }
          setFormError(submitError(r.status, typeof detail === "string" ? detail : undefined));
        }
      } catch {
        setFormError("Could not reach the server.");
      } finally {
        setPending(null);
        submitting.current = false;
      }
    },
    [loadRepos],
  );

  // Resolve the workspace, load repos, then replay a URL pasted before sign-in.
  useEffect(() => {
    let live = true;
    (async () => {
      try {
        const r = await fetch(`${API}/me/workspace`, { credentials: "include" });
        if (r.status === 401) {
          window.location.assign("/login");
          return;
        }
        if (!r.ok) throw new Error(`Request failed (${r.status})`);
        const { org_id } = (await r.json()) as { org_id: string };
        if (!live) return;
        setOrgId(org_id);
        await loadRepos(org_id);
        const stored = takePendingRepo();
        if (live && stored) {
          const p = parseRepoUrl(stored);
          if (p.ok) await addRepo(org_id, p.url, p.fullName);
        }
      } catch (e) {
        if (live) setLoadError((e as Error).message);
      }
    })();
    return () => {
      live = false;
      clearTimeout(hl.current);
    };
  }, [loadRepos, addRepo]);

  const indexing = repos?.some((r) => r.index_status === "indexing" || r.index_status === "pending") ?? false;
  useEffect(() => {
    if (!orgId || !indexing) return;
    const t = setInterval(() => {
      if (typeof document !== "undefined" && document.hidden) return;
      loadRepos(orgId);
    }, POLL_MS);
    return () => clearInterval(t);
  }, [orgId, indexing, loadRepos]);

  async function reindex(repoId: string) {
    if (!orgId) return;
    setRowErrors((p) => ({ ...p, [repoId]: "" }));
    setBusy((p) => ({ ...p, [repoId]: true }));
    try {
      const r = await apiFetch(`${API}/orgs/${orgId}/repos/${repoId}/ingest`, {
        method: "POST",
        credentials: "include",
      });
      if (r.status === 202) await loadRepos(orgId);
      else if (r.status === 409) setRowErrors((p) => ({ ...p, [repoId]: "Indexing is already running." }));
      else setRowErrors((p) => ({ ...p, [repoId]: `Could not start indexing (${r.status}).` }));
    } catch {
      setRowErrors((p) => ({ ...p, [repoId]: "Could not reach the server." }));
    } finally {
      setBusy((p) => ({ ...p, [repoId]: false }));
    }
  }

  const ready = repos !== null && orgId !== null;
  const empty = ready && repos.length === 0 && !pending;

  return (
    <main className="flex min-h-screen w-full flex-col bg-bg-dark">
      <DarkHeader
        title="Your repos"
        subtitle="Paste a public GitHub link to start asking questions."
        badge={repos ? repos.length : undefined}
      />
      <Panel>
        <RepoUrlForm
          submitLabel="Add repo"
          busy={!!pending}
          serverError={formError}
          hint="Works with https://github.com/owner/name or just owner/name."
          onSubmit={(p) => (orgId ? addRepo(orgId, p.url, p.fullName) : undefined)}
        />

        {loadError && (
          <p role="alert" className="text-danger">
            Could not load repositories: {loadError}
          </p>
        )}
        {!ready && !loadError && <RepoGridSkeleton />}

        {empty && (
          <div className="flex flex-col items-center gap-md py-lg text-center">
            <EmptyRow label="No repositories yet" />
            <p className="max-w-sm text-sm text-muted">Try one of these public repos with one click.</p>
            <div className="flex flex-wrap justify-center gap-sm">
              {EXAMPLES.map((ex) => (
                <Button
                  key={ex}
                  type="button"
                  variant="secondary"
                  size="sm"
                  onClick={() => orgId && addRepo(orgId, `https://github.com/${ex}`, ex)}
                >
                  {ex}
                </Button>
              ))}
            </div>
          </div>
        )}

        {ready && (repos.length > 0 || pending) && (
          <ul className="grid grid-cols-1 gap-md md:grid-cols-2 xl:grid-cols-3">
            {pending && (
              <li>
                <div
                  data-testid="optimistic-card"
                  className="flex h-full flex-col gap-md rounded-card bg-bg-card p-lg text-ink"
                >
                  <h3 className="break-words text-lg font-bold leading-tight tracking-tight">{pending}</h3>
                  <div className="flex items-center gap-sm text-sm text-muted">
                    <Spinner />
                    <span>Indexing...</span>
                  </div>
                  <div className="progress-track" role="progressbar" aria-label={`Indexing ${pending}`} />
                </div>
              </li>
            )}
            {repos.map((repo) => (
              <li key={repo.id}>
                <RepoCard
                  orgId={orgId}
                  repo={repo}
                  canReindex
                  busy={!!busy[repo.id]}
                  error={rowErrors[repo.id]}
                  highlight={highlightId === repo.id}
                  onReindex={() => reindex(repo.id)}
                />
              </li>
            ))}
          </ul>
        )}

        {orgId && (
          <p className="text-sm text-muted">
            Need a private repo or PR reviews?{" "}
            <ButtonLink variant="link" href={`${API}/orgs/${orgId}/github/install`}>
              Connect a private repo / enable PR reviews
            </ButtonLink>
          </p>
        )}
      </Panel>
    </main>
  );
}
