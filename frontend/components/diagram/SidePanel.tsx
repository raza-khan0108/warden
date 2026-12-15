"use client";

import type { GraphNodeOut } from "../../lib/viewer";
import { Button } from "../Button";
import { Pill } from "../Pill";
import { LANG_LABEL, languageKey } from "./model";

export function SidePanel({
  node,
  imports,
  importedBy,
  onSelect,
  onOpenCode,
  onClose,
  titleId,
}: {
  node: GraphNodeOut;
  imports: GraphNodeOut[];
  importedBy: GraphNodeOut[];
  onSelect: (id: string) => void;
  onOpenCode: (path: string, startLine: number, endLine: number) => void;
  onClose: () => void;
  titleId: string;
}) {
  const defs = node.definitions.slice(0, 8);
  const list = (title: string, items: GraphNodeOut[]) => (
    <section aria-label={title} className="flex flex-col gap-xs">
      <h3 className="text-xs font-bold uppercase tracking-tight text-muted">
        {title} ({items.length})
      </h3>
      {items.length === 0 ? (
        <p className="text-sm text-muted">None</p>
      ) : (
        <ul className="flex max-h-40 flex-col gap-xs overflow-y-auto">
          {items.map((n) => (
            <li key={n.id}>
              <button
                type="button"
                onClick={() => onSelect(n.id)}
                title={n.path}
                className="w-full truncate rounded-pill bg-bg-hatch px-sm py-xs text-left text-sm hover:text-accent"
              >
                {n.path}
              </button>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
  return (
    <div data-testid="side-panel" className="flex flex-col gap-md">
      <div className="flex items-start justify-between gap-sm">
        <div className="min-w-0">
          <h2 id={titleId} className="break-words text-lg font-bold tracking-tight">
            {node.label}
          </h2>
          <p className="break-all text-xs text-muted">{node.path}</p>
        </div>
        <Button type="button" variant="tertiary" size="sm" onClick={onClose} aria-label="Close panel">
          Close
        </Button>
      </div>
      <div className="flex flex-wrap items-center gap-xs">
        <Pill variant="pending">{LANG_LABEL[languageKey(node.language)]}</Pill>
        <Pill variant="active">{node.out_degree} imports</Pill>
        <Pill variant="active">{node.in_degree} imported by</Pill>
      </div>
      <Button type="button" onClick={() => onOpenCode(node.path, 1, 1)}>
        Open code
      </Button>
      {defs.length > 0 && (
        <section aria-label="Top definitions" className="flex flex-col gap-xs">
          <h3 className="text-xs font-bold uppercase tracking-tight text-muted">Top definitions</h3>
          <ul className="flex flex-col gap-xs">
            {defs.map((d) => (
              <li key={`${d.name}:${d.start_line}`}>
                <button
                  type="button"
                  onClick={() => onOpenCode(node.path, d.start_line, d.end_line)}
                  className="flex w-full items-center justify-between gap-sm rounded-pill bg-bg-hatch px-sm py-xs text-left text-sm hover:text-accent"
                >
                  <span className="min-w-0 truncate font-bold">{d.name}</span>
                  <span className="shrink-0 text-xs text-muted">
                    {d.kind} L{d.start_line}
                  </span>
                </button>
              </li>
            ))}
          </ul>
        </section>
      )}
      {list("Imports", imports)}
      {list("Imported by", importedBy)}
    </div>
  );
}
