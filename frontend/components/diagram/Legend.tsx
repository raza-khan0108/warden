import { LANG_DOT, LANG_LABEL } from "./model";

export function Legend() {
  return (
    <div
      data-testid="graph-legend"
      className="pointer-events-none absolute bottom-xs left-xs z-10 flex max-w-[calc(100%-1rem)] flex-wrap items-center gap-x-sm gap-y-xs rounded-card bg-bg-card px-sm py-xs text-xs text-muted"
    >
      {(Object.keys(LANG_LABEL) as (keyof typeof LANG_LABEL)[]).map((k) => (
        <span key={k} className="inline-flex items-center gap-xs">
          <span className={`h-2 w-2 rounded-pill ${LANG_DOT[k]}`} />
          {LANG_LABEL[k]}
        </span>
      ))}
      <span>Arrow: imports</span>
      <span>Badge: in + out</span>
    </div>
  );
}
