"use client";

import { FormEvent, useEffect, useId, useRef, useState } from "react";
import { API, apiFetch } from "../lib/api";
import { NAME_MAX, SLUG_MAX, isSubmittableSlug, slugRules, slugify } from "../lib/slug";
import { Dialog } from "./Dialog";
import { Button, ButtonLink } from "./Button";

export type CreatedOrg = { id: string | number; name: string; role: "owner" | "member" };

const fieldShell =
  "flex h-12 items-center rounded-field border border-line bg-bg-cream text-ink focus-within:border-accent";
const fieldInput =
  "h-full min-w-0 flex-1 bg-transparent px-md text-ink placeholder:text-muted focus:outline-none";

export function CreateOrgDialog({
  onClose,
  onCreated,
}: {
  onClose: () => void;
  onCreated: (org: CreatedOrg) => void;
}) {
  const uid = useId();
  const titleId = `${uid}-title`;
  const nameId = `${uid}-name`;
  const slugId = `${uid}-slug`;
  const rulesId = `${uid}-rules`;
  const slugErrId = `${uid}-slug-err`;

  const [name, setName] = useState("");
  const [slug, setSlug] = useState("");
  const [slugTouched, setSlugTouched] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [slugError, setSlugError] = useState<string | null>(null);
  const [formError, setFormError] = useState<"unauth" | string | null>(null);
  const [created, setCreated] = useState<CreatedOrg | null>(null);
  const slugRef = useRef<HTMLInputElement>(null);
  const successRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (created) successRef.current?.querySelector<HTMLElement>("a")?.focus();
  }, [created]);

  function onNameChange(v: string) {
    setName(v);
    if (!slugTouched) setSlug(slugify(v));
  }

  const rules = slugRules(slug);
  const canSubmit = name.trim().length > 0 && isSubmittableSlug(slug) && !submitting;

  async function onSubmit(e: FormEvent) {
    e.preventDefault();
    if (!canSubmit) return;
    setFormError(null);
    setSlugError(null);
    setSubmitting(true);
    try {
      const r = await apiFetch(`${API}/orgs`, {
        method: "POST",
        credentials: "include",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name: name.trim(), slug }),
      });
      if (r.status === 201) {
        const org: CreatedOrg = await r.json();
        onCreated(org);
        setCreated(org);
      } else if (r.status === 409) {
        setSlugError("That slug is taken");
        slugRef.current?.focus();
      } else if (r.status === 401) setFormError("unauth");
      else if (r.status === 422) setFormError("Please check the name and slug and try again.");
      else setFormError(`Something went wrong (${r.status}).`);
    } catch {
      setFormError("Could not reach the server.");
    } finally {
      setSubmitting(false);
    }
  }

  if (created) {
    return (
      <Dialog onClose={onClose} labelledBy={titleId}>
        <div ref={successRef} className="flex flex-col items-center gap-md text-center">
          <span
            aria-hidden
            className="flex h-16 w-16 items-center justify-center rounded-pill bg-accent text-3xl font-bold text-light"
          >
            ✓
          </span>
          <h2 id={titleId} className="text-2xl font-bold tracking-tight">
            {created.name} is ready
          </h2>
          <p className="text-sm text-muted">
            Next step: install the GitHub App so Warden can index your repositories.
          </p>
          <div className="mt-sm flex w-full flex-col gap-sm">
            <ButtonLink href={`${API}/orgs/${created.id}/github/install`}>
              Install GitHub App
            </ButtonLink>
            <Button type="button" variant="link" onClick={onClose} className="!no-underline">
              Do it later
            </Button>
          </div>
        </div>
      </Dialog>
    );
  }

  return (
    <Dialog onClose={onClose} labelledBy={titleId}>
      <form onSubmit={onSubmit} noValidate className="flex flex-col gap-lg">
        <div>
          <h2 id={titleId} className="text-2xl font-bold tracking-tight">
            Create an organization
          </h2>
          <p className="mt-xs text-sm text-muted">
            Organizations group your repositories, members and approvals.
          </p>
        </div>

        <div className="flex flex-col gap-xs">
          <label htmlFor={nameId} className="text-sm font-bold">
            Name
          </label>
          <div className={fieldShell}>
            <input
              id={nameId}
              data-autofocus
              value={name}
              maxLength={NAME_MAX}
              placeholder="Acme Platform"
              autoComplete="off"
              onChange={(e) => onNameChange(e.target.value)}
              className={fieldInput}
            />
          </div>
        </div>

        <div className="flex flex-col gap-xs">
          <div className="flex items-center justify-between">
            <label htmlFor={slugId} className="text-sm font-bold">
              Slug
            </label>
            {slugTouched && (
              <button
                type="button"
                onClick={() => {
                  setSlug(slugify(name));
                  setSlugTouched(false);
                  setSlugError(null);
                }}
                className="text-sm font-bold text-accent underline hover:text-accent-hover"
              >
                Reset to auto
              </button>
            )}
          </div>
          <div className={`${fieldShell} ${slugError ? "!border-danger" : ""}`}>
            <span aria-hidden className="select-none pl-md font-bold text-muted">
              @
            </span>
            <input
              id={slugId}
              ref={slugRef}
              value={slug}
              maxLength={SLUG_MAX + 20}
              placeholder="acme-platform"
              autoComplete="off"
              autoCapitalize="none"
              spellCheck={false}
              aria-invalid={slugError ? true : undefined}
              aria-describedby={`${rulesId}${slugError ? ` ${slugErrId}` : ""}`}
              onChange={(e) => {
                setSlugTouched(true);
                setSlugError(null);
                setSlug(e.target.value);
              }}
              className={`${fieldInput} pl-xs`}
            />
          </div>
          {slugError && (
            <p id={slugErrId} role="alert" className="text-sm font-bold text-danger">
              {slugError}
            </p>
          )}
          <ul id={rulesId} aria-label="Slug rules" className="mt-xs flex flex-wrap gap-xs">
            {rules.map((r) => (
              <li
                key={r.id}
                data-rule={r.id}
                data-met={r.met ? "true" : "false"}
                className={
                  "rounded-pill px-sm py-xs text-xs font-bold transition-colors motion-reduce:transition-none " +
                  (r.met ? "bg-chip-green text-ink" : "bg-bg-hatch text-muted")
                }
              >
                <span aria-hidden>{r.met ? "✓ " : ""}</span>
                {r.label}
              </li>
            ))}
          </ul>
          <p data-testid="identifier" className="text-sm text-muted">
            Identifier: <span className="font-bold text-ink">{slug ? `@${slug}` : "-"}</span>
          </p>
        </div>

        {formError && (
          <p role="alert" className="text-sm font-bold text-danger">
            {formError === "unauth" ? (
              <>
                You are not signed in.{" "}
                <a href={`${API}/auth/github/login`} className="underline">
                  Sign in
                </a>
              </>
            ) : (
              formError
            )}
          </p>
        )}

        <div className="flex flex-col-reverse items-stretch gap-sm md:flex-row md:items-center md:justify-end">
          <Button type="button" variant="link" onClick={onClose} className="!no-underline">
            Cancel
          </Button>
          <Button type="submit" disabled={!canSubmit} className="w-full md:w-auto">
            {submitting ? "Creating..." : "Create organization"}
          </Button>
        </div>
      </form>
    </Dialog>
  );
}
