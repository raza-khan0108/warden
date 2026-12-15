import type { JobKind } from "./repos";

export function exactTime(iso: string | null): string {
  if (!iso) return "-";
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? iso : d.toLocaleString();
}

/** "just now", "2 min ago", "3 h ago", "5 d ago", then a plain date. */
export function relativeTime(iso: string | null, now: number = Date.now()): string {
  if (!iso) return "-";
  const t = new Date(iso).getTime();
  if (Number.isNaN(t)) return iso;
  const s = Math.max(0, Math.floor((now - t) / 1000));
  if (s < 60) return "just now";
  const m = Math.floor(s / 60);
  if (m < 60) return `${m} min ago`;
  const h = Math.floor(m / 60);
  if (h < 24) return `${h} h ago`;
  const d = Math.floor(h / 24);
  if (d < 30) return `${d} d ago`;
  return new Date(t).toLocaleDateString();
}

/** Seconds below two minutes ("71 s"), then "2 min 5 s", then "1 h 4 min". Null if not computable. */
export function formatDuration(start: string | null, end: string | null): string | null {
  if (!start || !end) return null;
  const a = new Date(start).getTime();
  const b = new Date(end).getTime();
  if (Number.isNaN(a) || Number.isNaN(b) || b < a) return null;
  const s = Math.round((b - a) / 1000);
  if (s < 120) return `${s} s`;
  const m = Math.floor(s / 60);
  if (m < 60) return s % 60 ? `${m} min ${s % 60} s` : `${m} min`;
  const h = Math.floor(m / 60);
  return m % 60 ? `${h} h ${m % 60} min` : `${h} h`;
}

const KINDS: Record<JobKind, { label: string; description: string }> = {
  full: { label: "Full index", description: "Reads every file in the repository and rebuilds its search index." },
  issues: { label: "Issues & PRs", description: "Syncs issues and pull requests so they can be searched and cited." },
  incremental: { label: "Incremental update", description: "Re-indexes only the files that changed since the last run." },
};

export function jobKindLabel(kind: string): string {
  return KINDS[kind as JobKind]?.label ?? kind;
}
export function jobKindDescription(kind: string): string {
  return KINDS[kind as JobKind]?.description ?? "";
}

/** "acme/api" -> "api" */
export function shortRepoName(fullName: string): string {
  return fullName.split("/").pop() || fullName;
}

/** "acme/api" -> ["acme", "api"] */
export function splitRepoName(fullName: string): { owner: string; name: string } {
  const i = fullName.indexOf("/");
  return i === -1 ? { owner: "", name: fullName } : { owner: fullName.slice(0, i), name: fullName.slice(i + 1) };
}
