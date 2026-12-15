"use client";

import dynamic from "next/dynamic";
import { useEffect, useRef, useState } from "react";
import { API, apiFetch } from "../../../../../../lib/api";
import type { RepoOut } from "../../../../../../lib/repos";
import { fetchGraph, ViewerError, type GraphResponse } from "../../../../../../lib/viewer";
import {
  UPDATING_NOTE,
  TIMEOUT_TEXT,
  failureText,
  showMoreAvailable,
  truncationText,
  viewFor,
  nextPollDelay,
} from "../../../../../../lib/graph";
import { Button } from "../../../../../../components/Button";
import { Spinner } from "../../../../../../components/Spinner";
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
  const [resp, setResp] = useState<GraphResponse | null>(null);
  const [err, setErr] = useState<{ kind: string; message: string } | null>(null);
  const [timedOut, setTimedOut] = useState(false);
  const [limit, setLimit] = useState<number | undefined>(undefined);
  const [retryTick, setRetryTick] = useState(0);
  const retryRef = useRef(false);

  useEffect(() => {
    const ac = new AbortController();
    apiFetch(`${API}/orgs/${orgId}/repos`, { credentials: "include", signal: ac.signal })
      .then(async (r) => {
        if (!r.ok) return;
        const repos: RepoOut[] = await r.json();
        const repo = repos.find((x) => x.id === repoId);
        if (repo) setRepoName(repo.full_name);
      })
      .catch(() => {});
    return () => ac.abort();
  }, [orgId, repoId]);

  useEffect(() => {
    const ac = new AbortController();
    let timer: ReturnType<typeof setTimeout> | undefined;
    const started = Date.now();
    let attempt = 0;
    const retry = retryRef.current;
    retryRef.current = false;
    setErr(null);
    setTimedOut(false);

    const run = (first: boolean) => {
      fetchGraph(orgId, repoId, { limit, retry: first && retry }, ac.signal)
        .then((r) => {
          if (ac.signal.aborted) return;
          setResp(r);
          const delay = nextPollDelay(r.status, Date.now() - started, attempt++);
          if (delay !== null) timer = setTimeout(() => run(false), delay);
          else if (r.status === "building") setTimedOut(true);
        })
        .catch((e) => {
          if ((e as Error).name === "AbortError") return;
          if (e instanceof ViewerError) setErr({ kind: e.kind, message: e.message });
          else setErr({ kind: "other", message: "Could not load the diagram." });
        });
    };
    run(true);
    return () => {
      ac.abort();
      if (timer) clearTimeout(timer);
    };
  }, [orgId, repoId, limit, retryTick]);

  const view = viewFor(resp);
  const data = resp?.graph ?? null;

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
            {!data && !err && view !== "failed" && (
              <>
                <p role="status" className="flex items-center gap-sm">
                  <Spinner />
                  {timedOut ? TIMEOUT_TEXT : resp?.status === "building" ? "Building the diagram..." : "Loading diagram..."}
                </p>
                <Skeleton className="h-[70vh] min-h-[420px] w-full" />
              </>
            )}
            {view === "failed" && resp && (
              <div role="alert" className="flex flex-col items-start gap-md">
                <p className="text-danger">{failureText(resp)}</p>
                <Button
                  onClick={() => {
                    retryRef.current = true;
                    setRetryTick((t) => t + 1);
                  }}
                >
                  Retry
                </Button>
              </div>
            )}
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
                {view === "updating" && (
                  <p role="status" className="flex items-center gap-sm rounded-field bg-bg-hatch px-md py-sm text-sm text-muted">
                    <Spinner />
                    {UPDATING_NOTE}
                  </p>
                )}
                {resp?.stale && view === "ready" && (
                  <p role="status" className="rounded-field bg-bg-hatch px-md py-sm text-sm text-muted">
                    {UPDATING_NOTE}
                  </p>
                )}
                {data.truncated && (
                  <div role="status" className="flex flex-wrap items-center gap-md rounded-field bg-bg-hatch px-md py-sm text-sm text-muted">
                    <span>{truncationText(data)}</span>
                    {showMoreAvailable(data) && (
                      <Button size="sm" variant="secondary" onClick={() => setLimit(data.max_limit ?? resp?.max_limit)}>
                        Show more
                      </Button>
                    )}
                  </div>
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
