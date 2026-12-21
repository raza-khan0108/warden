"use client";

import dynamic from "next/dynamic";
import { useEffect, useRef, useState } from "react";
import { fetchOverview, ViewerError, type OverviewOut } from "../../lib/viewer";
import { Button } from "../Button";
import { EmptyRow } from "../EmptyRow";
import { Pill } from "../Pill";
import { Skeleton } from "../Skeleton";
import { Spinner } from "../Spinner";

// React Flow + ELK are heavy: load them client-side only, like the Graph tab.
const ArchDiagram = dynamic(() => import("./arch/ArchDiagram"), {
  ssr: false,
  loading: () => <Skeleton className="h-[75vh] min-h-[460px] w-full" />,
});

type State =
  | { kind: "idle" }
  | { kind: "loading" }
  | { kind: "ok"; data: OverviewOut }
  | { kind: "private"; message: string }
  | { kind: "budget"; message: string }
  | { kind: "error"; message: string };

export function AiOverview({ orgId, repoId, repoName }: { orgId: string; repoId: string; repoName?: string }) {
  const [state, setState] = useState<State>({ kind: "idle" });
  const ac = useRef<AbortController | null>(null);
  useEffect(() => () => ac.current?.abort(), []);

  async function run() {
    ac.current?.abort();
    const c = new AbortController();
    ac.current = c;
    setState({ kind: "loading" });
    try {
      const data = await fetchOverview(orgId, repoId, c.signal);
      setState({ kind: "ok", data });
    } catch (e) {
      if ((e as Error).name === "AbortError") return;
      if (e instanceof ViewerError) {
        if (e.kind === "private") setState({ kind: "private", message: e.message });
        else if (e.kind === "budget") setState({ kind: "budget", message: e.message });
        else setState({ kind: "error", message: e.message });
      } else setState({ kind: "error", message: "Could not generate the overview." });
    }
  }

  return (
    <div className="flex flex-col gap-md" data-testid="ai-overview">
      {state.kind === "idle" && (
        <div className="flex flex-col items-start gap-md rounded-card bg-bg-card p-lg">
          <h2 className="text-lg font-bold tracking-tight">AI overview</h2>
          <p className="max-w-xl text-sm text-muted">
            Summarises the repository into layers and components using a language model. It is
            AI-generated and may be wrong, so check it against the Graph tab.
          </p>
          <Button type="button" onClick={run}>
            Generate overview
          </Button>
        </div>
      )}
      {state.kind === "loading" && (
        <div role="status" className="flex items-center gap-sm rounded-card bg-bg-card p-lg">
          <Spinner />
          <span>Generating overview...</span>
        </div>
      )}
      {state.kind === "private" && (
        <div className="flex flex-col items-center gap-md rounded-card bg-bg-card p-lg text-center">
          <EmptyRow label="AI overview unavailable for private repositories" />
          <p className="max-w-md text-sm text-muted">
            Private repositories cannot use the free cloud providers, so no AI overview can be
            generated. The Graph tab works for every repository.
          </p>
          <p className="max-w-md text-xs text-muted">{state.message}</p>
        </div>
      )}
      {state.kind === "budget" && (
        <div role="alert" className="flex flex-col items-start gap-sm rounded-card bg-bg-card p-lg">
          <p className="font-bold">Token budget reached</p>
          <p className="text-sm text-muted">{state.message}</p>
        </div>
      )}
      {state.kind === "error" && (
        <div className="flex flex-wrap items-center gap-sm">
          <p role="alert" className="text-danger">
            {state.message}
          </p>
          <Button type="button" variant="secondary" size="sm" onClick={run}>
            Try again
          </Button>
        </div>
      )}
      {state.kind === "ok" && (
        <>
          <div className="flex flex-wrap items-center gap-sm text-sm text-muted">
            {state.data.source === "ai" ? <Pill variant="active">AI generated</Pill> : <Pill variant="pending">Fallback</Pill>}
            {state.data.cached && <Pill variant="pending">Cached</Pill>}
            {state.data.provider && (
              <span>
                {state.data.provider}
                {state.data.model ? ` / ${state.data.model}` : ""}
              </span>
            )}
            <span>
              at <code>{state.data.sha.slice(0, 7)}</code>
            </span>
            <Button type="button" variant="secondary" size="sm" onClick={run}>
              Regenerate
            </Button>
          </div>
          {state.data.source === "fallback" && (
            <p role="status" className="rounded-field bg-bg-hatch px-md py-sm text-sm text-muted">
              The AI output could not be used, so this is a plain folder-level overview.
            </p>
          )}
          {state.data.message && <p className="text-sm text-muted">{state.data.message}</p>}
          <p className="text-xs text-muted">AI-generated, check against the graph.</p>
          {state.data.arch.layers.length > 0 || state.data.arch.externals.length > 0 ? (
            <ArchDiagram arch={state.data.arch} orgId={orgId} repoId={repoId} repoName={repoName} sha={state.data.sha} />
          ) : (
            <EmptyRow label="Nothing to draw for this repository" />
          )}
        </>
      )}
    </div>
  );
}
