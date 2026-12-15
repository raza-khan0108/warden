import type { AnchorHTMLAttributes, ButtonHTMLAttributes } from "react";

/**
 * Button hierarchy (all fully rounded pills, no shadows):
 * - primary: the one main action in a view (accent)
 * - secondary: outlined, next-best action on light surfaces
 * - tertiary: quiet text action on cards
 * - ghost: outlined, for dark surfaces (DarkHeader actions)
 * - link: inline text link
 */
export type ButtonVariant = "primary" | "secondary" | "tertiary" | "ghost" | "link";
export type ButtonSize = "md" | "sm";

const base = "inline-flex items-center justify-center gap-xs rounded-pill text-center font-bold ";
const styles: Record<ButtonVariant, string> = {
  primary:
    base +
    "bg-accent text-light hover:bg-accent-hover disabled:cursor-not-allowed disabled:bg-status-pending disabled:text-muted disabled:hover:bg-status-pending",
  secondary:
    base +
    "border-2 border-ink text-ink hover:bg-bg-card disabled:cursor-not-allowed disabled:border-line disabled:text-muted disabled:hover:bg-transparent",
  tertiary:
    base +
    "text-ink hover:bg-bg-hatch disabled:cursor-not-allowed disabled:text-muted disabled:hover:bg-transparent",
  ghost:
    base +
    "border-2 border-muted-dark text-light hover:border-accent hover:text-accent disabled:cursor-not-allowed disabled:opacity-60",
  link: "inline-block font-bold text-accent underline hover:text-accent-hover",
};
const sizes: Record<ButtonSize, string> = {
  md: "px-xl py-sm",
  sm: "px-lg py-xs text-sm",
};

function cls(variant: ButtonVariant, size: ButtonSize, extra: string) {
  return `${styles[variant]} ${variant === "link" ? "" : sizes[size]} ${extra}`.trim();
}

export function Button({
  variant = "primary",
  size = "md",
  className = "",
  ...rest
}: { variant?: ButtonVariant; size?: ButtonSize } & ButtonHTMLAttributes<HTMLButtonElement>) {
  return <button className={cls(variant, size, className)} {...rest} />;
}

export function ButtonLink({
  variant = "primary",
  size = "md",
  className = "",
  ...rest
}: { variant?: ButtonVariant; size?: ButtonSize } & AnchorHTMLAttributes<HTMLAnchorElement>) {
  return <a className={cls(variant, size, className)} {...rest} />;
}
