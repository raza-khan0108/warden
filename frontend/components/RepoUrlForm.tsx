"use client";

import { useId, useState, type FormEvent } from "react";
import { parseRepoUrl, type ParsedRepo } from "../lib/repoUrl";
import { Button } from "./Button";
import { Spinner } from "./Spinner";

/**
 * Paste-a-link bar: visible label, inline validation, Enter submits, errors announced via aria-live.
 * `onSubmit` receives the normalised repo; return a string to show a server-side error.
 */
export function RepoUrlForm({
  onSubmit,
  busy = false,
  submitLabel = "Add repo",
  tone = "light",
  serverError,
  hint,
}: {
  onSubmit: (repo: Extract<ParsedRepo, { ok: true }>) => void | Promise<void>;
  busy?: boolean;
  submitLabel?: string;
  tone?: "light" | "dark";
  serverError?: string | null;
  hint?: string;
}) {
  const id = useId();
  const [value, setValue] = useState("");
  const [localError, setLocalError] = useState<string | null>(null);
  const error = localError ?? serverError ?? null;
  const labelTone = tone === "dark" ? "text-light" : "text-ink";
  const hintTone = tone === "dark" ? "text-muted-dark" : "text-muted";

  async function submit(e: FormEvent) {
    e.preventDefault();
    if (busy) return;
    const parsed = parseRepoUrl(value);
    if (!parsed.ok) {
      setLocalError(parsed.error);
      return;
    }
    setLocalError(null);
    await onSubmit(parsed);
  }

  return (
    <form onSubmit={submit} noValidate className="flex w-full flex-col gap-xs">
      <label htmlFor={id} className={`text-sm font-bold ${labelTone}`}>
        Paste a GitHub repo link
      </label>
      <div className="flex flex-col gap-sm sm:flex-row">
        <input
          id={id}
          name="repo-url"
          type="text"
          inputMode="url"
          autoComplete="off"
          autoCapitalize="none"
          spellCheck={false}
          value={value}
          onChange={(e) => {
            setValue(e.target.value);
            if (localError) setLocalError(null);
          }}
          placeholder="https://github.com/owner/name"
          aria-invalid={error ? true : undefined}
          aria-describedby={`${id}-msg`}
          className="min-w-0 flex-1 rounded-field border-2 border-line bg-bg-cream px-md py-sm text-ink placeholder:text-muted focus:border-accent focus:outline-none"
        />
        <Button type="submit" disabled={busy} aria-busy={busy} className="sm:shrink-0">
          {busy && <Spinner />}
          {busy ? "Adding" : submitLabel}
        </Button>
      </div>
      <div id={`${id}-msg`} aria-live="polite" className="min-h-5 text-sm">
        {error ? (
          <span role="alert" className={tone === "dark" ? "font-bold text-accent" : "font-bold text-danger"}>
            {error}
          </span>
        ) : (
          hint && <span className={hintTone}>{hint}</span>
        )}
      </div>
    </form>
  );
}
