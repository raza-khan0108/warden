export type Segment = { value: string; label: string };

/** `tone="dark"` (default) renders its own dark pill wrapper; `tone="light"` a cream one for use on the sage Panel. */
export function SegmentedControl({
  options,
  value,
  onChange,
  label,
  tone = "dark",
  disabled = false,
}: {
  options: Segment[];
  value: string;
  onChange: (value: string) => void;
  label?: string;
  tone?: "dark" | "light";
  disabled?: boolean;
}) {
  const light = tone === "light";
  return (
    <div
      role="tablist"
      aria-label={label}
      className={
        "inline-flex max-w-full flex-wrap items-center gap-xs self-start " +
        (light ? "rounded-pill bg-bg-cream p-xs" : "rounded-pill bg-bg-dark p-xs")
      }
    >
      {options.map((o) => {
        const active = o.value === value;
        return (
          <button
            key={o.value}
            type="button"
            role="tab"
            aria-selected={active}
            disabled={disabled}
            onClick={() => onChange(o.value)}
            className={
              "max-w-48 truncate rounded-pill px-md py-xs text-sm font-bold disabled:cursor-not-allowed disabled:opacity-60 " +
              (active
                ? "bg-accent text-light"
                : "bg-transparent hover:text-accent " + (light ? "text-ink" : "text-light"))
            }
          >
            {o.label}
          </button>
        );
      })}
    </div>
  );
}
