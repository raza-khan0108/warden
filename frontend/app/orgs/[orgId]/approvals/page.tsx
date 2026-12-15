"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { API, apiFetch, type ApprovalContext, type Severity, type ToolCallOut } from "../../../../lib/api";
import { callTitle, isPending, maxSeverity } from "../../../../lib/approvals";
import { DarkHeader } from "../../../../components/DarkHeader";
import { Panel } from "../../../../components/Panel";
import { SegmentedControl } from "../../../../components/SegmentedControl";
import { ListRow } from "../../../../components/ListRow";
import { EmptyRow } from "../../../../components/EmptyRow";
import { ButtonLink } from "../../../../components/Button";
import { Skeleton } from "../../../../components/Skeleton";
import { RelativeTime } from "../../../../components/RelativeTime";
import { ApprovalStatusPill } from "../../../../components/StatusPill";
import { ApprovalDialog } from "../../../../components/ApprovalDialog";

const POLL_MS = 10000;
const TABS = [
  { value: "pending", label: "Pending" },
  { value: "decided", label: "Decided" },
];

const ACCENT: Record<Severity | "none", { cls: string; label: string }> = {
  high: { cls: "bg-danger text-light", label: "High" },
  medium: { cls: "bg-accent text-light", label: "Med" },
  low: { cls: "bg-chip-green text-ink", label: "Low" },
  none: { cls: "bg-status-pending text-status-pending-text", label: "PR" },
};

export default function ApprovalsPage({ params }: { params: { orgId: string } }) {
  const { orgId } = params;
  const base = `${API}/orgs/${orgId}/approvals`;
  const [tab, setTab] = useState("pending");
  const [calls, setCalls] = useState<ToolCallOut[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [signedOut, setSignedOut] = useState(false);
  const [forbidden, setForbidden] = useState(false);
  const [orgName, setOrgName] = useState<string | undefined>();
  const [openId, setOpenId] = useState<string | null>(null);
  const [severities, setSeverities] = useState<Record<string, Severity | null>>({});
  const asked = useRef(new Set<string>());
  const inflight = useRef(false);

  useEffect(() => {
    apiFetch(`${API}/orgs`, { credentials: "include" })
      .then(async (r) => {
        if (!r.ok) return;
        const orgs: { id: string | number; name: string }[] = await r.json();
        setOrgName(orgs.find((o) => String(o.id) === orgId)?.name);
      })
      .catch(() => {});
  }, [orgId]);

  const load = useCallback(async () => {
    if (inflight.current) return;
    inflight.current = true;
    try {
      const r = await apiFetch(tab === "pending" ? `${base}?status=pending` : base, { credentials: "include" });
      if (r.status === 401) return setSignedOut(true);
      if (r.status === 403) {
        setForbidden(true);
        setCalls([]);
        return;
      }
      if (!r.ok) throw new Error(`Request failed (${r.status})`);
      const all: ToolCallOut[] = await r.json();
      setCalls(tab === "pending" ? all : all.filter((c) => !isPending(c)));
      setError(null);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      inflight.current = false;
    }
  }, [base, tab]);

  useEffect(() => {
    setCalls(null);
    load();
  }, [load]);

  useEffect(() => {
    if (tab !== "pending" || signedOut || forbidden) return;
    const t = setInterval(() => {
      if (typeof document !== "undefined" && document.hidden) return;
      load();
    }, POLL_MS);
    return () => clearInterval(t);
  }, [tab, signedOut, forbidden, load]);

  // Row severity comes from each call's review findings; fetched once per call, best effort.
  useEffect(() => {
    for (const c of (calls ?? []).slice(0, 30)) {
      if (asked.current.has(c.id)) continue;
      asked.current.add(c.id);
      apiFetch(`${base}/${c.id}/context`, { credentials: "include" })
        .then(async (r) => {
          if (!r.ok) return;
          const ctx: ApprovalContext = await r.json();
          setSeverities((p) => ({ ...p, [c.id]: maxSeverity(ctx.review?.findings) }));
        })
        .catch(() => {});
    }
  }, [calls, base]);

  function onDecided(out: ToolCallOut) {
    setCalls((prev) =>
      prev === null ? prev : tab === "pending" ? prev.filter((c) => c.id !== out.id) : prev.map((c) => (c.id === out.id ? out : c)),
    );
  }

  const open = calls?.find((c) => c.id === openId) ?? null;
  const [lastOpen, setLastOpen] = useState<ToolCallOut | null>(null);
  useEffect(() => {
    if (open) setLastOpen(open);
  }, [open]);
  const dialogCall = open ?? (openId ? lastOpen : null);

  return (
    <main className="flex min-h-screen w-full flex-col bg-bg-dark">
      <DarkHeader
        title="Approvals"
        subtitle={orgName}
        meta={
          <a href={`/orgs/${orgId}/repos`} className="font-bold text-light underline">
            ← Repositories
          </a>
        }
        badge={tab === "pending" && calls && !forbidden ? calls.length : undefined}
      />
      <Panel>
        {signedOut && (
          <div className="flex flex-col items-start gap-md">
            <p>Sign in to see approvals.</p>
            <ButtonLink href={`${API}/auth/github/login`}>Sign in with GitHub</ButtonLink>
          </div>
        )}

        {forbidden && (
          <div className="flex flex-col items-center gap-md py-xl text-center" data-testid="owner-only">
            <EmptyRow label="Owner only" />
            <p className="max-w-sm text-sm text-muted">
              Only the organization owner can review and approve actions. Ask an owner to approve pending requests.
            </p>
          </div>
        )}

        {!forbidden && !signedOut && (
          <SegmentedControl label="Approval state" tone="light" options={TABS} value={tab} onChange={setTab} />
        )}

        {error && (
          <p role="alert" className="text-danger">
            Could not load approvals: {error}
          </p>
        )}

        {!calls && !error && !signedOut && (
          <div role="status" aria-label="Loading approvals" className="grid grid-cols-1 gap-md md:grid-cols-2 xl:grid-cols-3">
            <Skeleton className="h-32" />
            <Skeleton className="hidden h-32 md:block" />
            <Skeleton className="hidden h-32 xl:block" />
          </div>
        )}

        {calls && !forbidden && calls.length === 0 && (
          <div className="flex justify-center py-xl">
            <EmptyRow label={tab === "pending" ? "Nothing waiting for approval" : "No decided requests yet"} />
          </div>
        )}

        {calls && !forbidden && calls.length > 0 && (
          <ul className="grid grid-cols-1 gap-md md:grid-cols-2 xl:grid-cols-3">
            {calls.map((c) => {
              const a = ACCENT[severities[c.id] ?? "none"];
              return (
                <li key={c.id}>
                  <button
                    type="button"
                    onClick={() => setOpenId(c.id)}
                    aria-label={`Review: ${callTitle(c)}`}
                    className="block h-full w-full rounded-card text-left focus-visible:outline focus-visible:outline-[3px] focus-visible:outline-offset-2 focus-visible:outline-accent"
                  >
                    <ListRow
                      title={callTitle(c)}
                      accent={a.label}
                      accentClass={a.cls}
                      trailing={
                        <>
                          <ApprovalStatusPill status={c.status} />
                          <RelativeTime iso={c.created_at} className="text-sm text-muted" />
                        </>
                      }
                    />
                  </button>
                </li>
              );
            })}
          </ul>
        )}
      </Panel>
      {dialogCall && (
        <ApprovalDialog
          key={dialogCall.id}
          orgId={orgId}
          call={dialogCall}
          onClose={() => setOpenId(null)}
          onDecided={onDecided}
        />
      )}
    </main>
  );
}
