"use client";

import { useState } from "react";
import { ButtonLink, Button } from "./Button";

export type DiffLineKind = "file" | "hunk" | "add" | "del" | "ctx" | "meta";

export function classifyDiffLine(line: string): DiffLineKind {
  if (line.startsWith("diff --git") || line.startsWith("+++ ") || line.startsWith("--- ")) return "file";
  if (line.startsWith("@@")) return "hunk";
  if (line.startsWith("+")) return "add";
  if (line.startsWith("-")) return "del";
  if (line.startsWith("\\") || line.startsWith("index ") || /^(new|deleted) file mode|^similarity |^rename /.test(line))
    return "meta";
  return "ctx";
}

// Same cited-line treatment as the code viewer: 15% tint plus a 3px bar.
const ROW: Record<DiffLineKind, string> = {
  file: "border-transparent bg-bg-hatch font-bold text-ink",
  hunk: "border-transparent bg-status-pending text-status-pending-text",
  add: "border-accent bg-accent/15",
  del: "border-danger bg-danger-tint",
  ctx: "border-transparent",
  meta: "border-transparent text-muted",
};
const GUTTER: Record<DiffLineKind, string> = {
  file: "",
  hunk: "",
  add: "+",
  del: "-",
  ctx: " ",
  meta: "",
};

export const DIFF_PAGE = 400;

/**
 * Unified-diff renderer. Every line is a plain React text node (never HTML), so
 * markup inside a diff is displayed, not interpreted.
 */
export function DiffView({
  diff,
  prUrl,
  truncated = false,
  pageSize = DIFF_PAGE,
}: {
  diff: string | null;
  prUrl?: string | null;
  truncated?: boolean;
  pageSize?: number;
}) {
  const [shown, setShown] = useState(pageSize);

  if (diff === null || diff === "") {
    return (
      <div className="flex flex-col items-start gap-sm" data-testid="diff-unavailable">
        <div className="bg-hatched w-full rounded-pill px-lg py-sm text-center text-sm text-muted">
          Diff not available
        </div>
        {prUrl && (
          <ButtonLink href={prUrl} target="_blank" rel="noopener noreferrer" variant="link">
            View the diff on GitHub
          </ButtonLink>
        )}
      </div>
    );
  }

  const lines = diff.replace(/\r\n/g, "\n").split("\n");
  if (lines[lines.length - 1] === "") lines.pop();
  const visible = lines.slice(0, shown);
  const hidden = lines.length - visible.length;

  return (
    <div className="flex flex-col gap-sm">
      <div
        data-testid="diff"
        role="region"
        aria-label="Pull request diff"
        tabIndex={0}
        className="max-h-[50vh] overflow-auto rounded-field border border-line bg-bg-cream font-mono text-xs leading-5 text-ink"
      >
        <div className="w-max min-w-full">
          {visible.map((line, i) => {
            const kind = classifyDiffLine(line);
            const gutter = GUTTER[kind];
            const text = kind === "add" || kind === "del" || (kind === "ctx" && line.startsWith(" ")) ? line.slice(1) : line;
            return (
              <div key={i} data-kind={kind} className={`flex border-l-[3px] ${ROW[kind]}`}>
                <span aria-hidden className="w-6 shrink-0 select-none text-center text-muted">
                  {gutter}
                </span>
                <span className="whitespace-pre pr-md">{text === "" ? " " : text}</span>
              </div>
            );
          })}
        </div>
      </div>
      {hidden > 0 && (
        <div className="flex items-center gap-sm">
          <Button type="button" size="sm" variant="secondary" onClick={() => setShown((n) => n + pageSize)}>
            Show more
          </Button>
          <span className="text-sm text-muted">{hidden} more lines</span>
        </div>
      )}
      {truncated && (
        <p className="text-sm text-muted">
          This diff was cut off to keep it small.{" "}
          {prUrl && (
            <a href={prUrl} target="_blank" rel="noopener noreferrer" className="font-bold text-accent underline">
              View the full diff on GitHub
            </a>
          )}
        </p>
      )}
    </div>
  );
}
