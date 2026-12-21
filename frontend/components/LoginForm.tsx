"use client";

import { useEffect, useState } from "react";
import { API } from "../lib/api";
import { Button, ButtonLink } from "./Button";

type Providers = { github: boolean; google: boolean };

export function loginErrorMessage(code: string | null | undefined): string | null {
  if (!code) return null;
  if (code === "access_denied") return "Sign-in was cancelled or not allowed. Please try again.";
  return "Sign-in failed. Please try again.";
}

const OFF_TIP = "Not available yet";

function Provider({
  label,
  href,
  enabled,
  variant,
}: {
  label: string;
  href: string;
  enabled: boolean;
  variant: "primary" | "secondary";
}) {
  if (enabled) {
    return (
      <ButtonLink href={href} variant={variant} className="w-full !py-md">
        {label}
      </ButtonLink>
    );
  }
  return (
    <Button
      type="button"
      variant={variant}
      disabled
      title={OFF_TIP}
      aria-label={`${label} (${OFF_TIP.toLowerCase()})`}
      className="w-full !py-md"
    >
      {label}
    </Button>
  );
}

export function LoginForm({ error }: { error?: string | null }) {
  // null while loading or if the lookup fails: leave buttons enabled and let the backend decide.
  const [providers, setProviders] = useState<Providers | null>(null);

  useEffect(() => {
    let live = true;
    fetch(`${API}/auth/providers`)
      .then((r) => (r.ok ? r.json() : null))
      .then((d: Providers | null) => live && d && setProviders(d))
      .catch(() => {});
    return () => {
      live = false;
    };
  }, []);

  const message = loginErrorMessage(error);
  return (
    <main className="flex min-h-screen w-full flex-col items-center justify-center bg-bg-dark p-lg">
      <div className="flex w-full max-w-md flex-col gap-md rounded-panel bg-bg-card p-xl text-ink">
        <h1 className="text-3xl font-bold tracking-tight">Sign in to Warden</h1>
        <p className="text-sm text-muted">Choose how you want to continue.</p>
        <div aria-live="polite">
          {message && (
            <p role="alert" className="bg-danger-tint rounded-field px-md py-sm text-sm font-bold text-danger">
              {message}
            </p>
          )}
        </div>
        <Provider
          label="Continue with GitHub"
          href={`${API}/auth/github/login`}
          enabled={providers?.github ?? true}
          variant="primary"
        />
        <Provider
          label="Continue with Google"
          href={`${API}/auth/google/login`}
          enabled={providers?.google ?? true}
          variant="secondary"
        />
        <p className="text-center text-sm text-muted">
          Warden is read-only and never writes to your repos without your approval.
        </p>
      </div>
    </main>
  );
}
