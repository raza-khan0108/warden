import type { SelectHTMLAttributes } from "react";

/** Native select styled like TextField (rounded-field, token colours) with a chevron. */
export function SelectField({
  label,
  className = "",
  children,
  ...rest
}: { label: string } & SelectHTMLAttributes<HTMLSelectElement>) {
  return (
    <label className="flex flex-col gap-xs text-sm font-bold">
      {label}
      <span className="relative block">
        <select
          {...rest}
          className={`w-full appearance-none rounded-field border border-line bg-bg-cream py-sm pl-md pr-xl font-normal text-ink focus:border-accent focus:outline-none disabled:opacity-60 ${className}`}
        >
          {children}
        </select>
        <svg
          aria-hidden
          viewBox="0 0 20 20"
          className="pointer-events-none absolute right-sm top-1/2 h-4 w-4 -translate-y-1/2 text-ink"
        >
          <path d="M5 7.5l5 5 5-5" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" />
        </svg>
      </span>
    </label>
  );
}
