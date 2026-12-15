"use client";

import { forwardRef } from "react";
import { Button } from "../Button";

export type ToolbarProps = {
  query: string;
  onQuery: (q: string) => void;
  matchCount: number | null;
  onExpandAll: () => void;
  onCollapseAll: () => void;
  onFit: () => void;
  onZoomIn: () => void;
  onZoomOut: () => void;
  onExportPng: () => void;
  onExportSvg: () => void;
  onCopyMermaid: () => void;
  status: string;
};

export const Toolbar = forwardRef<HTMLInputElement, ToolbarProps>(function Toolbar(p, ref) {
  const b = "!px-md !py-xs text-sm";
  return (
    <div role="toolbar" aria-label="Graph controls" className="flex flex-wrap items-center gap-xs">
      <label className="flex min-w-40 flex-1 items-center gap-xs sm:max-w-xs">
        <span className="sr-only">Search files</span>
        <input
          ref={ref}
          type="search"
          value={p.query}
          onChange={(e) => p.onQuery(e.target.value)}
          placeholder="Search files ( / )"
          className="w-full rounded-field border border-line bg-bg-cream px-md py-xs text-sm text-ink focus:border-accent focus:outline-none"
        />
      </label>
      {p.matchCount !== null && (
        <span role="status" className="text-sm font-bold text-ink">
          {p.matchCount} {p.matchCount === 1 ? "match" : "matches"}
        </span>
      )}
      <Button type="button" variant="secondary" className={b} onClick={p.onExpandAll}>
        Expand all
      </Button>
      <Button type="button" variant="secondary" className={b} onClick={p.onCollapseAll}>
        Collapse all
      </Button>
      <Button type="button" variant="secondary" className={b} onClick={p.onFit}>
        Fit
      </Button>
      <Button type="button" variant="secondary" className={b} onClick={p.onZoomOut} aria-label="Zoom out">
        -
      </Button>
      <Button type="button" variant="secondary" className={b} onClick={p.onZoomIn} aria-label="Zoom in">
        +
      </Button>
      <Button type="button" variant="secondary" className={b} onClick={p.onExportPng}>
        PNG
      </Button>
      <Button type="button" variant="secondary" className={b} onClick={p.onExportSvg}>
        SVG
      </Button>
      <Button type="button" variant="secondary" className={b} onClick={p.onCopyMermaid}>
        Copy Mermaid
      </Button>
      <span role="status" aria-live="polite" className="text-sm text-muted">
        {p.status}
      </span>
    </div>
  );
});
