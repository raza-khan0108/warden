import type { ReactNode } from "react";

/** Full-width dark header; inner content centered (max-w-5xl) to line up with Panel. */
export function DarkHeader({
  title,
  subtitle,
  meta,
  badge,
  action,
}: {
  title: string;
  subtitle?: string;
  meta?: ReactNode;
  badge?: ReactNode;
  action?: ReactNode;
}) {
  return (
    <header className="w-full bg-bg-dark pb-lg pt-xl text-light">
      <div className="mx-auto flex w-full max-w-5xl items-end justify-between gap-md px-lg">
        <div className="min-w-0 flex-1">
          {(meta || badge !== undefined) && (
            <div className="mb-md flex items-center justify-end gap-sm text-sm text-muted-dark md:justify-start">
              {meta}
              {badge !== undefined && (
                <span className="inline-flex min-w-6 items-center justify-center rounded-pill bg-accent px-xs text-xs font-bold text-light">
                  {badge}
                </span>
              )}
            </div>
          )}
          <h1 className="text-4xl font-bold tracking-tight">{title}</h1>
          {subtitle && <p className="mt-xs text-sm text-muted-dark">{subtitle}</p>}
        </div>
        {action && <div className="shrink-0">{action}</div>}
      </div>
    </header>
  );
}
