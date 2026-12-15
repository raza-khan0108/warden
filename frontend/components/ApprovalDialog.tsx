"use client";

import { Markdown } from "./Markdown";
import { useEffect, useId, useState } from "react";
import { API, apiFetch, type ApprovalContext, type Finding, type ToolCallOut } from "../lib/api";
import { callBody, callNumber, callRepo, callTitle, isPending, maxSeverity, SEVERITY_LABEL } from "../lib/approvals";
import { Dialog } from "./Dialog";
import { Button, ButtonLink } from "./Button";
import { ApprovalStatusPill } from "./StatusPill";
import { DiffView } from "./DiffView";
import { Skeleton } from "./Skeleton";
import { RelativeTime } from "./RelativeTime";
import { Spinner } from "./Spinner";

export const SEVERITY_CHIP: Record<string, string> = {
  high: "bg-danger text-light",
  medium: "bg-accent text-light",
  low: "bg-chip-green text-ink",
};

function FindingRow({ f }: { f: Finding }) {
  return (
    <li className="flex flex-col gap-xs rounded-field bg-bg-cream p-md" data-testid="finding">
      <div className="flex flex-wrap items-center gap-xs">
        <span
          data-severity={f.severity}
          className={`rounded-pill px-sm py-xs text-xs font-bold uppercase ${SEVERITY_CHIP[f.severity] ?? "bg-status-pending text-status-pending-text"}`}
        >
          {f.severity}
        </span>
        <span className="rounded-pill bg-bg-hatch px-sm py-xs text-xs font-bold text-muted">{f.category}</span>
        <span className="break-all font-mono text-xs text-muted">
          {f.path}
          {f.line !== null && f.line !== undefined ? `:${f.line}` : ""}
        </span>
      </div>
      <p className="font-bold tracking-tight">{f.title}</p>
      <Markdown text={f.detail} className="text-sm text-muted" />
    </li>
  );
}

function errorFor(status: number): string {
  if (status === 409) return "This request was already decided or has expired. Refresh the list to see its state.";
  if (status === 403) return "Only the organization owner can approve or reject.";
  if (status === 404) return "This request no longer exists.";
  return `Something went wrong (${status}).`;
}

/** Detail + decision dialog for one pending/decided tool call. Mount only while open. */
export function ApprovalDialog({
  orgId,
  call,
  onClose,
  onDecided,
}: {
  orgId: string;
  call: ToolCallOut;
  onClose: () => void;
  onDecided: (call: ToolCallOut) => void;
}) {
  const uid = useId();
  const titleId = `${uid}-title`;
  const reasonId = `${uid}-reason`;
  const [ctx, setCtx] = useState<ApprovalContext | null>(null);
  const [ctxError, setCtxError] = useState<string | null>(null);
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState<"approve" | "reject" | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [done, setDone] = useState<ToolCallOut | null>(null);

  useEffect(() => {
    let live = true;
    apiFetch(`${API}/orgs/${orgId}/approvals/${call.id}/context`, { credentials: "include" })
      .then(async (r) => {
        if (!live) return;
        if (!r.ok) setCtxError(errorFor(r.status));
        else setCtx(await r.json());
      })
      .catch(() => live && setCtxError("Could not reach the server."));
    return () => {
      live = false;
    };
  }, [orgId, call.id]);

  const repo = callRepo(call) ?? ctx?.repo_full_name ?? null;
  const number = callNumber(call) ?? ctx?.pr_number ?? null;
  const target = repo && number !== null ? `${repo}#${number}` : (repo ?? "the target");
  const body = callBody(call) ?? ctx?.comment_body ?? null;
  const findings = ctx?.review?.findings ?? [];
  const sev = maxSeverity(findings);
  const pending = isPending(call);
  const isComment = call.tool === "post_pr_comment";

  async function decide(kind: "approve" | "reject") {
    if (busy) return;
    setBusy(kind);
    setError(null);
    try {
      const r = await apiFetch(`${API}/orgs/${orgId}/approvals/${call.id}/${kind}`, {
        method: "POST",
        credentials: "include",
        ...(kind === "reject"
          ? {
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify(reason.trim() ? { reason: reason.trim() } : {}),
            }
          : {}),
      });
      if (!r.ok) {
        setError(errorFor(r.status));
        return;
      }
      const out: ToolCallOut = await r.json();
      onDecided(out);
      setDone(out);
    } catch {
      setError("Could not reach the server.");
    } finally {
      setBusy(null);
    }
  }

  if (done) {
    const ok = done.status !== "failed" && done.status !== "rejected";
    const rejected = done.status === "rejected";
    const rawUrl = done.result?.html_url;
    const url = typeof rawUrl === "string" && rawUrl.startsWith("https://github.com/") ? rawUrl : null;
    return (
      <Dialog onClose={onClose} labelledBy={titleId} wide>
        <div className="flex flex-col items-center gap-md text-center">
          <span
            aria-hidden
            className={`flex h-16 w-16 items-center justify-center rounded-pill text-3xl font-bold text-light ${ok || rejected ? "bg-accent" : "bg-danger"}`}
          >
            {ok || rejected ? "✓" : "!"}
          </span>
          <h2 id={titleId} className="text-2xl font-bold tracking-tight">
            {rejected ? `Rejected: nothing was posted to ${target}` : ok ? `Posted to ${target}` : "Approved, but posting failed"}
          </h2>
          {!ok && !rejected && done.error && <p className="text-sm text-danger">{done.error}</p>}
          <p className="text-sm text-muted">
            {rejected ? "The draft was discarded." : ok ? "The comment is now on the pull request." : "Check the error above and try again from the PR."}
          </p>
          <div className="mt-sm flex w-full flex-col gap-sm md:w-auto">
            {url && (
              <ButtonLink href={url} target="_blank" rel="noopener noreferrer">
                Open on GitHub
              </ButtonLink>
            )}
            <Button type="button" variant="link" onClick={onClose} className="!no-underline" data-autofocus>
              Back to approvals
            </Button>
          </div>
        </div>
      </Dialog>
    );
  }

  return (
    <Dialog onClose={onClose} labelledBy={titleId} wide>
      <div className="flex flex-col gap-lg">
        <div className="flex flex-col gap-xs">
          <div className="flex flex-wrap items-center gap-sm">
            <ApprovalStatusPill status={call.status} />
            {sev && (
              <span className={`rounded-pill px-sm py-xs text-xs font-bold uppercase ${SEVERITY_CHIP[sev]}`}>
                {SEVERITY_LABEL[sev]} severity
              </span>
            )}
            <RelativeTime iso={call.created_at} className="text-sm text-muted" />
          </div>
          <h2 id={titleId} className="text-2xl font-bold tracking-tight">
            {callTitle(call)}
          </h2>
          {ctx?.pr_url && (
            <a
              href={ctx.pr_url}
              target="_blank"
              rel="noopener noreferrer"
              className="self-start font-bold text-accent underline hover:text-accent-hover"
            >
              Open {repo && number !== null ? `${repo}#${number}` : "the pull request"} on GitHub
            </a>
          )}
        </div>

        {ctxError && (
          <p role="alert" className="text-sm font-bold text-danger">
            Could not load details: {ctxError}
          </p>
        )}

        <section className="flex flex-col gap-xs">
          <h3 className="text-lg font-bold tracking-tight">Exact comment</h3>
          {body !== null ? (
            <pre
              data-testid="comment-body"
              className="max-h-64 overflow-auto whitespace-pre-wrap break-words rounded-field border border-line bg-bg-cream p-md font-mono text-xs leading-5"
            >
              {body}
            </pre>
          ) : (
            <p className="text-sm text-muted">This request has no comment text.</p>
          )}
        </section>

        <section className="flex flex-col gap-xs">
          <h3 className="text-lg font-bold tracking-tight">Findings</h3>
          {!ctx && !ctxError && <Skeleton className="h-20" />}
          {ctx && findings.length === 0 && (
            <div className="bg-hatched rounded-pill px-lg py-sm text-center text-sm text-muted">No findings recorded</div>
          )}
          {findings.length > 0 && (
            <ul className="flex flex-col gap-xs">
              {findings.map((f, i) => (
                <FindingRow key={i} f={f} />
              ))}
            </ul>
          )}
        </section>

        {isComment && (
          <section className="flex flex-col gap-xs">
            <h3 className="text-lg font-bold tracking-tight">Diff</h3>
            {!ctx && !ctxError && <Skeleton className="h-32" />}
            {ctx && (
              <DiffView
                diff={ctx.diff_source === "stored" ? ctx.diff : null}
                prUrl={ctx.pr_url}
                truncated={ctx.diff_truncated}
              />
            )}
          </section>
        )}

        {!pending && (
          <p className="text-sm text-muted">
            {call.decision === "reject" ? "Rejected" : call.decision === "approve" ? "Approved" : "Closed"}
            {call.decision_reason ? `: ${call.decision_reason}` : ""}
            {call.error ? ` (${call.error})` : ""}
          </p>
        )}

        {pending && (
          <div className="flex flex-col gap-md border-t border-line pt-lg">
            <div className="flex flex-col gap-xs">
              <label htmlFor={reasonId} className="text-sm font-bold">
                Reason for rejecting (optional)
              </label>
              <textarea
                id={reasonId}
                value={reason}
                maxLength={1000}
                rows={2}
                onChange={(e) => setReason(e.target.value)}
                className="rounded-field border border-line bg-bg-cream p-md text-ink placeholder:text-muted focus:border-accent focus:outline-none"
              />
            </div>
            <p className="text-sm text-muted">
              {isComment
                ? `Approving posts this comment to ${target} on GitHub as Warden.`
                : `Approving runs ${call.tool.replace(/_/g, " ")} on ${target}.`}{" "}
              Rejecting posts nothing.
            </p>
            {error && (
              <p role="alert" className="text-sm font-bold text-danger">
                {error}
              </p>
            )}
            <div className="flex flex-col-reverse items-stretch gap-sm md:flex-row md:items-center md:justify-end">
              <Button type="button" variant="link" onClick={onClose} className="!no-underline" data-autofocus>
                Cancel
              </Button>
              <Button type="button" variant="secondary" disabled={busy !== null} onClick={() => decide("reject")}>
                {busy === "reject" && <Spinner />}
                {busy === "reject" ? "Rejecting..." : "Reject"}
              </Button>
              <Button type="button" disabled={busy !== null} onClick={() => decide("approve")}>
                {busy === "approve" && <Spinner />}
                {busy === "approve" ? "Posting..." : isComment ? `Approve: post to ${target}` : "Approve"}
              </Button>
            </div>
          </div>
        )}
        {!pending && (
          <div className="flex justify-end">
            <Button type="button" variant="link" onClick={onClose} className="!no-underline" data-autofocus>
              Close
            </Button>
          </div>
        )}
      </div>
    </Dialog>
  );
}
