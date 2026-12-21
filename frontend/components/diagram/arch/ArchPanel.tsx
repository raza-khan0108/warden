"use client";

import { Button } from "../../Button";
import { Pill } from "../../Pill";

export type Link = { id: string; name: string; label: string; style: "solid" | "dotted" };

/** A path is treated as a file when its last segment has an extension; folders show as text only. */
export const isFilePath = (p: string | null): p is string => !!p && !p.endsWith("/") && /\.[A-Za-z0-9]+$/.test(p.split("/").pop() ?? "");

export function ArchPanel({
  name,
  path,
  incoming,
  outgoing,
  onSelect,
  onOpenFile,
  onClose,
  titleId,
}: {
  name: string;
  path: string | null;
  incoming: Link[];
  outgoing: Link[];
  onSelect: (id: string) => void;
  onOpenFile: (path: string) => void;
  onClose: () => void;
  titleId: string;
}) {
  const list = (title: string, items: Link[]) => (
    <section aria-label={title} className="flex flex-col gap-xs">
      <h3 className="text-xs font-bold uppercase tracking-tight text-muted">
        {title} ({items.length})
      </h3>
      {items.length === 0 ? (
        <p className="text-sm text-muted">None</p>
      ) : (
        <ul className="flex max-h-48 flex-col gap-xs overflow-y-auto">
          {items.map((l, i) => (
            <li key={`${l.id}:${i}`}>
              <button
                type="button"
                onClick={() => onSelect(l.id)}
                className="flex w-full items-center justify-between gap-sm rounded-pill bg-bg-hatch px-sm py-xs text-left text-sm hover:text-accent"
              >
                <span className="min-w-0 truncate font-bold">{l.name}</span>
                <span className="shrink-0 text-xs text-muted">
                  {l.label}
                  {l.style === "dotted" ? " (indirect)" : ""}
                </span>
              </button>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
  return (
    <div data-testid="arch-panel" className="flex flex-col gap-md">
      <div className="flex items-start justify-between gap-sm">
        <div className="min-w-0">
          <h2 id={titleId} className="break-words text-lg font-bold tracking-tight">
            {name}
          </h2>
          {path && <p className="break-all font-mono text-xs text-muted">{path}</p>}
        </div>
        <Button type="button" variant="tertiary" size="sm" onClick={onClose} aria-label="Close panel">
          Close
        </Button>
      </div>
      <div className="flex flex-wrap items-center gap-xs">
        <Pill variant="active">{outgoing.length} outgoing</Pill>
        <Pill variant="pending">{incoming.length} incoming</Pill>
      </div>
      {isFilePath(path) && (
        <Button type="button" onClick={() => onOpenFile(path)}>
          Open file
        </Button>
      )}
      {list("Outgoing", outgoing)}
      {list("Incoming", incoming)}
    </div>
  );
}
