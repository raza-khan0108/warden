"use client";

import { useEffect, useId, useState } from "react";
import { API, apiFetch } from "../lib/api";
import type { GithubRepo, RepoOut } from "../lib/repos";
import { Dialog } from "./Dialog";
import { Button, ButtonLink } from "./Button";
import { EmptyRow } from "./EmptyRow";
import { Pill } from "./Pill";

export function ConnectRepoDialog({
  orgId,
  onClose,
  onConnected,
}: {
  orgId: string;
  onClose: () => void;
  onConnected: (repo: RepoOut) => void;
}) {
  const titleId = `${useId()}-title`;
  const [repos, setRepos] = useState<GithubRepo[] | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [notConnected, setNotConnected] = useState(false);
  const [busyId, setBusyId] = useState<number | null>(null);
  const [formError, setFormError] = useState<string | null>(null);
  const [created, setCreated] = useState<RepoOut | null>(null);

  useEffect(() => {
    let live = true;
    apiFetch(`${API}/orgs/${orgId}/github/repos`, { credentials: "include" })
      .then(async (r) => {
        if (!live) return;
        if (r.status === 409) setNotConnected(true);
        else if (!r.ok) setLoadError(`Could not load GitHub repositories (${r.status}).`);
        else setRepos(await r.json());
      })
      .catch(() => live && setLoadError("Could not reach the server."));
    return () => {
      live = false;
    };
  }, [orgId]);

  async function connect(g: GithubRepo) {
    setFormError(null);
    setBusyId(g.github_repo_id);
    try {
      const r = await apiFetch(`${API}/orgs/${orgId}/repos`, {
        method: "POST",
        credentials: "include",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          github_repo_id: g.github_repo_id,
          full_name: g.full_name,
          default_branch: g.default_branch,
        }),
      });
      if (r.status === 201) {
        const body: { repo: RepoOut } = await r.json();
        onConnected(body.repo);
        setCreated(body.repo);
      } else if (r.status === 409) setFormError("That repository is already connected.");
      else if (r.status === 422)
        setFormError("That repository is not available to the GitHub App installation.");
      else setFormError(`Something went wrong (${r.status}).`);
    } catch {
      setFormError("Could not reach the server.");
    } finally {
      setBusyId(null);
    }
  }

  if (created) {
    return (
      <Dialog onClose={onClose} labelledBy={titleId}>
        <div className="flex flex-col items-center gap-md text-center">
          <span
            aria-hidden
            className="flex h-16 w-16 items-center justify-center rounded-pill bg-accent text-3xl font-bold text-light"
          >
            ✓
          </span>
          <h2 id={titleId} className="text-2xl font-bold tracking-tight">
            {created.full_name} is ready
          </h2>
          <p className="text-sm text-muted">
            Next step: indexing has started. Follow its progress on the repository card.
          </p>
          <div className="mt-sm flex w-full flex-col gap-sm">
            <Button type="button" onClick={onClose}>
              View repository
            </Button>
            <Button type="button" variant="link" onClick={onClose} className="!no-underline">
              Do it later
            </Button>
          </div>
        </div>
      </Dialog>
    );
  }

  return (
    <Dialog onClose={onClose} labelledBy={titleId}>
      <div className="flex flex-col gap-lg">
        <div>
          <h2 id={titleId} className="text-2xl font-bold tracking-tight">
            Connect a repository
          </h2>
          <p className="mt-xs text-sm text-muted">
            Choose a repository the GitHub App can access.
          </p>
        </div>
        {!repos && !loadError && !notConnected && <p>Loading...</p>}
        {loadError && (
          <p role="alert" className="text-sm font-bold text-danger">
            {loadError}
          </p>
        )}
        {notConnected && (
          <div className="flex flex-col items-start gap-sm">
            <p className="text-sm">GitHub is not connected for this organization.</p>
            <ButtonLink href={`${API}/orgs/${orgId}/github/install`}>Install GitHub App</ButtonLink>
          </div>
        )}
        {repos && repos.length === 0 && <EmptyRow label="No repositories available" />}
        {repos && repos.length > 0 && (
          <ul className="flex flex-col gap-sm">
            {repos.map((g) => (
              <li
                key={g.github_repo_id}
                className="flex items-center justify-between gap-sm rounded-field border border-line bg-bg-cream px-md py-sm"
              >
                <span className="min-w-0 break-words font-bold">
                  {g.full_name}
                  {g.private && <span className="ml-xs text-xs text-muted">private</span>}
                </span>
                {g.connected ? (
                  <Pill variant="active">connected</Pill>
                ) : (
                  <Button
                    type="button"
                    className="!px-lg !py-xs text-sm"
                    disabled={busyId !== null}
                    aria-label={`Connect ${g.full_name}`}
                    onClick={() => connect(g)}
                  >
                    {busyId === g.github_repo_id ? "Connecting..." : "Connect"}
                  </Button>
                )}
              </li>
            ))}
          </ul>
        )}
        {formError && (
          <p role="alert" className="text-sm font-bold text-danger">
            {formError}
          </p>
        )}
        <div className="flex justify-end">
          <Button type="button" variant="link" onClick={onClose} className="!no-underline">
            Cancel
          </Button>
        </div>
      </div>
    </Dialog>
  );
}
