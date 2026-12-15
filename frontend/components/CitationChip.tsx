import { citationChipLabel, citationTarget, type Citation } from "../lib/chat";

const CHIP =
  "max-w-full truncate rounded-pill bg-chip-blue px-md py-xs font-mono text-xs font-bold text-ink hover:bg-accent hover:text-light focus:outline-none focus-visible:ring-2 focus-visible:ring-accent";

/** Clickable citation chip. Code/doc open the viewer; issue/PR open the GitHub URL in a new tab. */
export function CitationChip({
  citation,
  onOpen,
}: {
  citation: Citation;
  onOpen: (c: Citation) => void;
}) {
  const target = citationTarget(citation);
  const label = citationChipLabel(citation);
  if (target.kind === "external") {
    return (
      <a
        href={target.url}
        target="_blank"
        rel="noopener noreferrer"
        title={target.url}
        aria-label={`Open ${label} on GitHub (new tab)`}
        className={CHIP}
      >
        {label}
      </a>
    );
  }
  const full = `${citation.repo}/${citation.path}@${citation.sha.slice(0, 7)}:${citation.start_line}-${citation.end_line}`;
  return (
    <button type="button" title={full} aria-label={`Open ${full}`} onClick={() => onOpen(citation)} className={CHIP}>
      {label}
    </button>
  );
}
