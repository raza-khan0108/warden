"use client";

import { useEffect, useState } from "react";
import { API } from "../../../../../../lib/api";
import type { RepoOut } from "../../../../../../lib/repos";
import { fetchDiagram, ViewerError, type DiagramOut } from "../../../../../../lib/viewer";
import { DarkHeader } from "../../../../../../components/DarkHeader";
import { Panel } from "../../../../../../components/Panel";
import { EmptyRow } from "../../../../../../components/EmptyRow";
import { ButtonLink } from "../../../../../../components/Button";
import { MermaidDiagram } from "../../../../../../components/MermaidDiagram";

export default function DiagramPage({ params }: { params: { orgId: string; repoId: string } }) {
  const { orgId, repoId } = params;
  const [repoName, setRepoName] = useState<string | null>(null);
  const [data, setData] = useState<DiagramOut | null>(null);
  const [err, setErr] = useState<{ kind: string; message: string } | null>(null);

  useEffect(() => {
    const ac = new AbortController();
    fetch(`${API}/orgs/${orgId}/repos`, { credentials: "include", signal: ac.signal })
      .then(async (r) => {
        if (!r.ok) return;
        const repos: RepoOut[] = await r.json();
        const repo = repos.find((x) => x.id === repoId);
        if (repo) setRepoName(repo.full_name);
      })
      .catch(() => {});
    fetchDiagram(orgId, repoId, ac.signal)
      .then(setData)
      .catch((e) => {
        if ((e as Error).name === "AbortError") return;
        if (e instanceof ViewerError) setErr({ kind: e.kind, message: e.message });
        else setErr({ kind: "other", message: "Could not load the diagram." });
      });
    return () => ac.abort();
  }, [orgId, repoId]);

  return (
    <main className="flex min-h-screen w-full flex-col bg-bg-dark">
      <DarkHeader
        title="Architecture diagram"
        subtitle={repoName ?? undefined}
        meta={
          <a href={`/orgs/${orgId}/repos`} className="font-bold text-light underline">
            ← Repositories
          </a>
        }
      />
      <Panel>
        {!data && !err && <p>Loading diagram...</p>}
        {err?.kind === "signed_out" && (
          <div className="flex flex-col items-start gap-md">
            <p>Sign in to see this diagram.</p>
            <ButtonLink href={`${API}/auth/github/login`}>Sign in with GitHub</ButtonLink>
          </div>
        )}
        {err?.kind === "conflict" && (
          <div className="flex flex-col items-center gap-md py-xl text-center">
            <EmptyRow label="Diagram not available yet" />
            <p className="max-w-sm text-sm text-muted">{err.message}</p>
          </div>
        )}
        {err && err.kind !== "signed_out" && err.kind !== "conflict" && (
          <p role="alert" className="text-danger">
            {err.kind === "not_found" ? "Repository or diagram not found." : err.message}
          </p>
        )}
        {data && (
          <>
            <div className="flex flex-wrap items-center gap-sm text-sm text-muted">
              <span>
                <span className="font-bold text-ink">{data.nodes}</span> nodes
              </span>
              <span>
                <span className="font-bold text-ink">{data.edges}</span> edges
              </span>
              <span>
                at <code>{data.sha.slice(0, 7)}</code>
              </span>
            </div>
            {data.truncated && (
              <p role="status" className="rounded-field bg-bg-hatch px-md py-sm text-sm text-muted">
                This diagram shows only the most connected parts of the repository.
              </p>
            )}
            {data.message && <p className="text-sm text-muted">{data.message}</p>}
            {data.mermaid.trim() ? (
              <MermaidDiagram source={data.mermaid} />
            ) : (
              <EmptyRow label="Nothing to draw for this repository" />
            )}
          </>
        )}
      </Panel>
    </main>
  );
}
