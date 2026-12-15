"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Dialog } from "./Dialog";
import { SegmentedControl } from "./SegmentedControl";
import { Button } from "./Button";
import { formatTime } from "../lib/repos";
import {
  fetchBlame,
  fetchFile,
  ViewerError,
  type BlameOut,
  type BlameRange,
  type FileOut,
} from "../lib/viewer";

export type ViewerTarget = {
  orgId: string;
  repoId: string;
  repoName?: string;
  path: string;
  sha: string;
  startLine: number;
  endLine: number;
};

type Tab = "code" | "raw" | "blame";
const TABS = [
  { value: "code", label: "Code" },
  { value: "raw", label: "Raw" },
  { value: "blame", label: "Blame" },
];

// Cited lines: accent tint at 15% plus a 3px solid accent bar on the left edge.
// Non-cited lines carry a transparent bar so line text stays aligned.
const LINE = "flex border-l-[3px] ";
const lineClass = (on: boolean) => LINE + (on ? "border-accent bg-accent/15" : "border-transparent");

function errText(e: unknown, what: string): string {
  if (e instanceof ViewerError) {
    if (e.kind === "not_found") return `${what} is not viewable here.`;
    if (e.kind === "signed_out") return "Sign in again to view this file.";
    return e.message;
  }
  return `Could not load ${what.toLowerCase()}.`;
}

export function CodeViewerDialog({ target, onClose }: { target: ViewerTarget; onClose: () => void }) {
  const { orgId, repoId, path, sha, startLine, endLine } = target;
  const [tab, setTab] = useState<Tab>("code");
  const [file, setFile] = useState<FileOut | null>(null);
  const [fileErr, setFileErr] = useState<string | null>(null);
  const [blame, setBlame] = useState<BlameOut | null>(null);
  const [blameErr, setBlameErr] = useState<string | null>(null);
  const [blameLoading, setBlameLoading] = useState(false);
  const blameRequested = useRef(false);
  const [rawScope, setRawScope] = useState<"cited" | "whole">("cited");
  const [copied, setCopied] = useState(false);
  const hl = useRef<HTMLDivElement>(null);

  useEffect(() => {
    const ac = new AbortController();
    fetchFile(orgId, repoId, path, sha, ac.signal)
      .then(setFile)
      .catch((e) => {
        if ((e as Error).name !== "AbortError") setFileErr(errText(e, "This file"));
      });
    return () => ac.abort();
  }, [orgId, repoId, path, sha]);

  const loadBlame = useCallback(() => {
    setBlameLoading(true);
    setBlameErr(null);
    fetchBlame(orgId, repoId, path, sha)
      .then(setBlame)
      .catch((e) => setBlameErr(errText(e, "Blame")))
      .finally(() => setBlameLoading(false));
  }, [orgId, repoId, path, sha]);

  function changeTab(v: string) {
    setTab(v as Tab);
    if (v === "blame" && !blameRequested.current) {
      blameRequested.current = true;
      loadBlame();
    }
  }

  const lines = useMemo(() => (file ? file.content.split("\n") : []), [file]);

  useEffect(() => {
    if (tab === "code" && file) hl.current?.scrollIntoView?.({ block: "center" });
  }, [tab, file]);

  const rawText = useMemo(() => {
    if (!file) return "";
    if (rawScope === "whole") return file.content;
    return lines.slice(startLine - 1, endLine).join("\n");
  }, [file, lines, rawScope, startLine, endLine]);

  async function copy() {
    try {
      await navigator.clipboard.writeText(rawText);
      setCopied(true);
      setTimeout(() => setCopied(false), 2000);
    } catch {
      setCopied(false);
    }
  }

  const inRange = (n: number) => n >= startLine && n <= endLine;

  return (
    <Dialog onClose={onClose} labelledBy="viewer-title" wide>
      <div className="flex flex-col gap-md">
        <div className="flex items-start justify-between gap-md">
          <div className="min-w-0">
            <h2 id="viewer-title" className="break-all text-xl font-bold tracking-tight">
              {path}
            </h2>
            <p className="text-sm text-muted">
              {target.repoName && <>{target.repoName} · </>}
              <code>{sha.slice(0, 7)}</code> · lines {startLine}-{endLine}
            </p>
          </div>
          <Button type="button" onClick={onClose} className="!px-lg !py-xs text-sm">
            Close
          </Button>
        </div>

        <SegmentedControl tone="dark" label="Viewer mode" options={TABS} value={tab} onChange={changeTab} />

        {file?.stale && (
          <p role="status" className="rounded-field bg-bg-hatch px-md py-sm text-sm text-muted">
            This file changed since this answer. Showing the version Warden last indexed, so cited lines may differ.
          </p>
        )}

        {fileErr && (
          <p role="alert" className="text-danger">
            {fileErr}
          </p>
        )}
        {!file && !fileErr && <p>Loading...</p>}

        {file && tab === "code" && (
          <div
            data-testid="code-view"
            className="max-h-[60vh] overflow-auto rounded-field border border-line bg-bg-cream py-xs font-mono text-xs"
          >
            {lines.map((ln, i) => {
              const n = i + 1;
              const on = inRange(n);
              return (
                <div
                  key={n}
                  ref={n === startLine ? hl : undefined}
                  data-line={n}
                  data-highlight={on ? "true" : undefined}
                  className={lineClass(on)}
                >
                  <span className="w-12 shrink-0 select-none px-sm text-right text-muted">{n}</span>
                  <span className="whitespace-pre pr-md">{ln || " "}</span>
                </div>
              );
            })}
          </div>
        )}

        {file && tab === "raw" && (
          <div className="flex flex-col gap-sm">
            <div className="flex flex-wrap items-center gap-sm">
              <label className="flex items-center gap-xs text-sm font-bold">
                <input
                  type="checkbox"
                  checked={rawScope === "whole"}
                  onChange={(e) => setRawScope(e.target.checked ? "whole" : "cited")}
                />
                {rawScope === "whole" ? "Whole file" : "Cited lines"}
              </label>
              <Button type="button" onClick={copy} className="!px-lg !py-xs text-sm">
                {copied ? "Copied" : "Copy"}
              </Button>
              <span role="status" className="sr-only">
                {copied ? "Copied" : ""}
              </span>
            </div>
            <pre
              data-testid="raw-view"
              className="max-h-[60vh] overflow-auto rounded-field border border-line bg-bg-cream p-md font-mono text-xs"
            >
              {rawText}
            </pre>
          </div>
        )}

        {tab === "blame" && (
          <div className="flex flex-col gap-sm">
            {blameLoading && <p>Loading blame...</p>}
            {blameErr && (
              <div className="flex flex-wrap items-center gap-sm">
                <p role="alert" className="text-danger">
                  {blameErr}
                </p>
                <Button type="button" onClick={loadBlame} className="!px-lg !py-xs text-sm">
                  Retry
                </Button>
              </div>
            )}
            {blame && file && (
              <BlameView ranges={blame.ranges} lines={lines} inRange={inRange} />
            )}
            {blame && !file && !fileErr && <p>Loading...</p>}
          </div>
        )}
      </div>
    </Dialog>
  );
}

function BlameView({
  ranges,
  lines,
  inRange,
}: {
  ranges: BlameRange[];
  lines: string[];
  inRange: (n: number) => boolean;
}) {
  return (
    <div
      data-testid="blame-view"
      className="max-h-[60vh] overflow-auto rounded-field border border-line bg-bg-cream font-mono text-xs"
    >
      {ranges.map((r) => (
        <div key={`${r.start_line}-${r.end_line}`} data-testid="blame-range" className="flex border-b border-line">
          <div className="w-56 shrink-0 bg-bg-hatch p-sm font-sans">
            <div className="font-bold">{r.login ?? r.author}</div>
            <div className="text-muted">
              <code>{r.commit_sha.slice(0, 7)}</code> · {formatTime(r.date)}
            </div>
            <div className="truncate text-muted" title={r.message_summary}>
              {r.message_summary}
            </div>
          </div>
          <div className="min-w-0 flex-1 overflow-x-auto py-xs">
            {Array.from({ length: r.end_line - r.start_line + 1 }, (_, i) => r.start_line + i).map((n) => (
              <div
                key={n}
                data-highlight={inRange(n) ? "true" : undefined}
                className={lineClass(inRange(n))}
              >
                <span className="w-12 shrink-0 select-none px-sm text-right text-muted">{n}</span>
                <span className="whitespace-pre pr-md">{lines[n - 1] || " "}</span>
              </div>
            ))}
          </div>
        </div>
      ))}
    </div>
  );
}
