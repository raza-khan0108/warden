export type Segment = { value: string; label: string };

export function SegmentedControl({
  options,
  value,
  onChange,
  label,
}: {
  options: Segment[];
  value: string;
  onChange: (value: string) => void;
  label?: string;
}) {
  return (
    <div role="tablist" aria-label={label} className="inline-flex items-center gap-xs">
      {options.map((o) => {
        const active = o.value === value;
        return (
          <button
            key={o.value}
            type="button"
            role="tab"
            aria-selected={active}
            onClick={() => onChange(o.value)}
            className={
              "rounded-pill px-md py-xs text-sm font-bold " +
              (active ? "bg-accent text-light" : "bg-transparent text-light hover:text-accent")
            }
          >
            {o.label}
          </button>
        );
      })}
    </div>
  );
}
