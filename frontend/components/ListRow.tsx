import type { ReactNode } from "react";

/** Card row with left accent block; reads well in a grid (trailing wraps below). */
export function ListRow({
  title,
  subtitle,
  accent,
  trailing,
  highlight = false,
}: {
  title: string;
  subtitle?: string;
  accent?: ReactNode;
  trailing?: ReactNode;
  highlight?: boolean;
}) {
  return (
    <div
      data-highlight={highlight ? "true" : undefined}
      className={
        "flex h-full items-stretch overflow-hidden rounded-card bg-bg-card text-ink outline outline-[3px] outline-offset-2 transition-[outline-color] duration-700 motion-reduce:transition-none " +
        (highlight ? "outline-accent" : "outline-transparent")
      }
    >
      <div className="flex min-w-16 items-center justify-center bg-accent px-sm text-lg font-bold text-light">
        {accent}
      </div>
      <div className="flex min-w-0 flex-1 flex-col justify-between gap-md p-lg">
        <div className="flex flex-col gap-xs">
          <span className="break-words text-lg font-bold tracking-tight">{title}</span>
          {subtitle && <span className="text-sm text-muted">{subtitle}</span>}
        </div>
        {trailing && <div className="flex flex-wrap items-center gap-sm">{trailing}</div>}
      </div>
    </div>
  );
}
