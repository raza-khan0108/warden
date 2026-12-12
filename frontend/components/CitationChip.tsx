import { citationLabel, type Citation } from "../lib/chat";

/** Clickable citation chip labelled `file@sha7:start-end`; opens the code viewer. */
export function CitationChip({
  citation,
  onOpen,
}: {
  citation: Citation;
  onOpen: (c: Citation) => void;
}) {
  const full = `${citation.repo}/${citation.path}@${citation.sha.slice(0, 7)}:${citation.start_line}-${citation.end_line}`;
  return (
    <button
      type="button"
      title={full}
      aria-label={`Open ${full}`}
      onClick={() => onOpen(citation)}
      className="max-w-full truncate rounded-pill bg-chip-blue px-md py-xs font-mono text-xs font-bold text-ink hover:bg-accent hover:text-light focus:outline-none focus-visible:ring-2 focus-visible:ring-accent"
    >
      {citationLabel(citation)}
    </button>
  );
}
