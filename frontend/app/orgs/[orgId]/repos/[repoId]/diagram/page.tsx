"use client";

import dynamic from "next/dynamic";
import { useEffect, useState } from "react";
import { API } from "../../../../../../lib/api";
import type { RepoOut } from "../../../../../../lib/repos";
import { fetchGraph, ViewerError, type GraphOut } from "../../../../../../lib/viewer";
import { DarkHeader } from "../../../../../../components/DarkHeader";
import { Panel } from "../../../../../../components/Panel";
import { EmptyRow } from "../../../../../../components/EmptyRow";
import { ButtonLink } from "../../../../../../components/Button";
import { SegmentedControl } from "../../../../../../components/SegmentedControl";
import { Skeleton } from "../../../../../../components/Skeleton";
import { AiOverview } from "../../../../../../components/diagram/AiOverview";

// React Flow + ELK are heavy: load them only on this page, client-side.
const GraphCanvas = dynamic(() => import("../../../../../../components/diagram/GraphCanvas"), {
  ssr: false,
  loading: () => <Skeleton className="h-[70vh] min-h-[420px] w-full" />,
});

type Tab = "graph" | "ai";
const TABS = [
  { value: "graph", label: "Graph" },
  { value: "ai", label: "AI overview" },
];

export default function DiagramPage({ params }: { params: { orgId: string; repoId: string } }) {
  const { orgId, repoId } = params;
  const [tab, setTab] = useState<Tab>("graph");
  const [repoName, setRepoName] = useState<string | null>(null);
  const [data, setData] = useState<GraphOut | null>(null);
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
    fetchGraph(orgId, repoId, ac.signal)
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
        <SegmentedControl options={TABS} value={tab} onChange={(v) => setTab(v as Tab)} label="Diagram view" tone="light" />
        {tab === "ai" && <AiOverview orgId={orgId} repoId={repoId} />}
        {tab === "graph" && (
          <>
            {!data && !err && <p>Loading diagram...</p>}
            {!data && !err && <Skeleton className="h-[70vh] min-h-[420px] w-full" />}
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
                    <span className="font-bold text-ink">{data.nodes.length}</span> files shown
                  </span>
                  <span>
                    <span className="font-bold text-ink">{data.edges.length}</span> imports
                  </span>
                  <span>
                    at <code>{data.sha.slice(0, 7)}</code>
                  </span>
                </div>
                {data.truncated && (
                  <p role="status" className="rounded-field bg-bg-hatch px-md py-sm text-sm text-muted">
                    Showing the {data.nodes.length} most connected of {data.total_modules} files and{" "}
                    {data.total_edges} imports. Smaller files are left out.
                  </p>
                )}
                {data.nodes.length > 0 ? (
                  <GraphCanvas graph={data} orgId={orgId} repoId={repoId} repoName={repoName ?? undefined} />
                ) : (
                  <EmptyRow label="Nothing to draw for this repository" />
                )}
              </>
            )}
          </>
        )}
      </Panel>
    </main>
  );
}
