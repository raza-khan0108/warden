import type { ReactNode } from "react";

export type PillVariant = "pending" | "active" | "owner" | "member" | "failed";

const styles: Record<PillVariant, string> = {
  pending: "bg-status-pending text-status-pending-text",
  active: "bg-status-active text-status-active-text",
  owner: "bg-status-active text-status-active-text",
  member: "bg-status-pending text-status-pending-text",
  failed: "bg-danger text-light",
};

export function Pill({ variant, children }: { variant: PillVariant; children?: ReactNode }) {
  return (
    <span
      data-variant={variant}
      className={`inline-block rounded-pill px-sm py-xs text-xs font-bold uppercase tracking-tight ${styles[variant]}`}
    >
      {children ?? variant}
    </span>
  );
}
