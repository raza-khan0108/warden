"use client";

import { FormEvent, useId, useState } from "react";
import { API, apiFetch, type PrReviewOut } from "../lib/api";
import { Dialog } from "./Dialog";
import { Button } from "./Button";
import { ReviewStatusPill } from "./StatusPill";

function errText(status: number): string {
  if (status === 404) return "Pull request not found in this repository.";
  if (status === 409) return "This repository can't be reviewed right now (access lost or not active).";
  if (status === 502) return "GitHub could not be reached. Try again shortly.";
  if (status === 422) return "Enter a valid pull request number.";
  return `Something went wrong (${status}).`;
}

/** Ask Warden to review one PR; shows the returned review status. Mount only while open. */
export function ReviewPrDialog({
  orgId,
  repoId,
  repoName,
  onClose,
  onSubmitted,
}: {
  orgId: string;
  repoId: string;
  repoName: string;
  onClose: () => void;
  onSubmitted: (review: PrReviewOut) => void;
}) {
  const uid = useId();
  const [num, setNum] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [result, setResult] = useState<PrReviewOut | null>(null);
  const n = Number(num);
  const valid = /^\d+$/.test(num.trim()) && n > 0;

  async function submit(e: FormEvent) {
    e.preventDefault();
    if (!valid || busy) return;
    setBusy(true);
    setError(null);
    try {
      const r = await apiFetch(`${API}/orgs/${orgId}/repos/${repoId}/pulls/${n}/review`, {
        method: "POST",
        credentials: "include",
      });
      if (r.status === 200 || r.status === 202) {
        const review: PrReviewOut = await r.json();
        setResult(review);
        onSubmitted(review);
      } else setError(errText(r.status));
    } catch {
      setError("Could not reach the server.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <Dialog onClose={onClose} labelledBy={`${uid}-t`}>
      <form onSubmit={submit} noValidate className="flex flex-col gap-lg">
        <div>
          <h2 id={`${uid}-t`} className="text-2xl font-bold tracking-tight">
            Review a pull request
          </h2>
          <p className="mt-xs text-sm text-muted">
            Warden drafts a review of {repoName}. Nothing is posted until an owner approves it.
          </p>
        </div>
        <div className="flex flex-col gap-xs">
          <label htmlFor={`${uid}-n`} className="text-sm font-bold">
            PR number
          </label>
          <input
            id={`${uid}-n`}
            data-autofocus
            inputMode="numeric"
            value={num}
            autoComplete="off"
            placeholder="12"
            onChange={(e) => setNum(e.target.value)}
            className="h-12 rounded-field border border-line bg-bg-cream px-md text-ink placeholder:text-muted focus:border-accent focus:outline-none"
          />
        </div>
        {error && (
          <p role="alert" className="text-sm font-bold text-danger">
            {error}
          </p>
        )}
        {result && (
          <div role="status" className="flex flex-col gap-xs rounded-field bg-bg-cream p-md text-sm">
            <div className="flex items-center gap-sm">
              <span className="font-bold">
                PR #{result.pr_number}
              </span>
              <ReviewStatusPill status={result.status} />
            </div>
            {result.skip_reason && <span className="text-muted">{result.skip_reason}</span>}
          </div>
        )}
        <div className="flex flex-col-reverse items-stretch gap-sm md:flex-row md:items-center md:justify-end">
          <Button type="button" variant="link" onClick={onClose} className="!no-underline">
            {result ? "Close" : "Cancel"}
          </Button>
          <Button type="submit" disabled={!valid || busy} className="w-full md:w-auto">
            {busy ? "Requesting..." : "Review PR"}
          </Button>
        </div>
      </form>
    </Dialog>
  );
}
