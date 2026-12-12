import type { InputHTMLAttributes } from "react";

export function TextField({
  label,
  error,
  ...rest
}: { label: string; error?: string } & InputHTMLAttributes<HTMLInputElement>) {
  return (
    <label className="flex flex-col gap-xs text-sm font-bold">
      {label}
      <input
        {...rest}
        className="rounded-pill border border-line bg-bg-card px-md py-sm font-normal text-ink focus:border-accent focus:outline-none"
      />
      {error && <span className="text-sm text-danger">{error}</span>}
    </label>
  );
}
