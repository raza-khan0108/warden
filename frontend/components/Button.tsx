import type { AnchorHTMLAttributes, ButtonHTMLAttributes } from "react";

type Variant = "primary" | "link";

const styles: Record<Variant, string> = {
  primary:
    "inline-block rounded-pill bg-accent px-xl py-sm text-center font-bold text-light hover:bg-accent-hover disabled:opacity-60",
  link: "inline-block font-bold text-accent underline hover:text-accent-hover",
};

export function Button({
  variant = "primary",
  className = "",
  ...rest
}: { variant?: Variant } & ButtonHTMLAttributes<HTMLButtonElement>) {
  return <button className={`${styles[variant]} ${className}`} {...rest} />;
}

export function ButtonLink({
  variant = "primary",
  className = "",
  ...rest
}: { variant?: Variant } & AnchorHTMLAttributes<HTMLAnchorElement>) {
  return <a className={`${styles[variant]} ${className}`} {...rest} />;
}
