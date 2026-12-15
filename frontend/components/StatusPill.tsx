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
