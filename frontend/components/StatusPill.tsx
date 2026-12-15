import type { IndexStatus, JobStatus } from "../lib/repos";
import { Pill, type PillVariant } from "./Pill";

const indexVariant: Record<IndexStatus, PillVariant> = {
  pending: "pending",
  indexing: "pending",
  ready: "active",
  failed: "failed",
};
const jobVariant: Record<JobStatus, PillVariant> = {
  queued: "pending",
  running: "pending",
  completed: "active",
  failed: "failed",
};

/** Single mapping from repo index status to the shared Pill. */
export function IndexStatusPill({ status }: { status: IndexStatus }) {
  return <Pill variant={indexVariant[status]}>{status}</Pill>;
}

/** Single mapping from job status to the shared Pill. */
export function JobStatusPill({ status }: { status: JobStatus }) {
  return <Pill variant={jobVariant[status]}>{status}</Pill>;
}

const approvalVariant: Record<string, PillVariant> = {
  pending_approval: "pending",
  approved: "pending",
  executed: "active",
  rejected: "failed",
  failed: "failed",
  expired: "member",
};
const approvalLabel: Record<string, string> = { pending_approval: "pending", executed: "posted" };

/** Approval (tool call) status -> shared Pill. */
export function ApprovalStatusPill({ status }: { status: string }) {
  return <Pill variant={approvalVariant[status] ?? "member"}>{approvalLabel[status] ?? status.replace(/_/g, " ")}</Pill>;
}

const reviewVariant: Record<string, PillVariant> = {
  queued: "pending",
  running: "pending",
  awaiting_approval: "pending",
  posted: "active",
  rejected: "failed",
  failed: "failed",
  superseded: "member",
  skipped: "member",
};

/** PR review status -> shared Pill. */
export function ReviewStatusPill({ status }: { status: string }) {
  return <Pill variant={reviewVariant[status] ?? "member"}>{status.replace(/_/g, " ")}</Pill>;
}
