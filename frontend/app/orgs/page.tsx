"use client";

import { FormEvent, useEffect, useState } from "react";
import { API } from "../../lib/api";
import { isValidSlug, slugify } from "../../lib/slug";

type Org = { id: string | number; name: string; role: "owner" | "member" };

export default function OrgsPage() {
  const [orgs, setOrgs] = useState<Org[] | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    fetch(`${API}/orgs`, { credentials: "include" })
      .then((r) => {
        if (!r.ok) throw new Error(`Request failed (${r.status})`);
        return r.json();
      })
      .then(setOrgs)
      .catch((e: Error) => setError(e.message));
  }, []);

  const [name, setName] = useState("");
  const [slug, setSlug] = useState("");
  const [slugTouched, setSlugTouched] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [formError, setFormError] = useState<"slug-taken" | "unauth" | string | null>(null);

  function onNameChange(v: string) {
    setName(v);
    if (!slugTouched) setSlug(slugify(v));
  }

  async function onSubmit(e: FormEvent) {
    e.preventDefault();
    setFormError(null);
    if (!name.trim()) return setFormError("Name is required.");
    if (!isValidSlug(slug))
      return setFormError("Slug may only use lowercase letters, numbers and single dashes.");
    setSubmitting(true);
    try {
      const r = await fetch(`${API}/orgs`, {
        method: "POST",
        credentials: "include",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name: name.trim(), slug }),
      });
      if (r.status === 201) {
        const org: Org = await r.json();
        setOrgs((prev) => [...(prev ?? []), org]);
        setName("");
        setSlug("");
        setSlugTouched(false);
      } else if (r.status === 409) setFormError("slug-taken");
      else if (r.status === 401) setFormError("unauth");
      else if (r.status === 422) setFormError("Please check the name and slug and try again.");
      else setFormError(`Something went wrong (${r.status}).`);
    } catch {
      setFormError("Could not reach the server.");
    } finally {
      setSubmitting(false);
    }
  }

  const inputCls =
    "rounded-pill border border-line bg-bg-cream px-md py-xs text-ink focus:outline-none focus:border-accent";

  return (
    <main className="mx-auto max-w-2xl p-xl">
      <h1 className="text-3xl font-bold tracking-tight">Your organizations</h1>
      {error && <p className="mt-md">Could not load organizations: {error}</p>}
      {!orgs && !error && <p className="mt-md">Loading...</p>}
      <ul className="mt-lg flex flex-col gap-md">
        {orgs?.map((org) => (
          <li
            key={org.id}
            className="flex items-center justify-between gap-md rounded-card border border-line bg-bg-cream p-lg"
          >
            <div className="flex items-center gap-sm">
              <span className="text-lg font-bold tracking-tight">{org.name}</span>
              <span
                className={
                  "rounded-pill px-sm py-xs text-sm font-bold " +
                  (org.role === "owner"
                    ? "bg-status-active text-status-active-text"
                    : "bg-status-pending text-status-pending-text")
                }
              >
                {org.role}
              </span>
            </div>
            {org.role === "owner" && (
              <a
                href={`${API}/orgs/${org.id}/github/install`}
                className="rounded-pill bg-accent px-lg py-xs font-bold text-light hover:bg-accent-hover"
              >
                Install GitHub App
              </a>
            )}
          </li>
        ))}
      </ul>
      <form
        onSubmit={onSubmit}
        className="mt-xl flex flex-col gap-md rounded-card border border-line bg-bg-cream p-lg"
      >
        <h2 className="text-lg font-bold tracking-tight">Create organization</h2>
        <label className="flex flex-col gap-xs text-sm font-bold">
          Name
          <input
            className={inputCls}
            value={name}
            onChange={(e) => onNameChange(e.target.value)}
            required
          />
        </label>
        <label className="flex flex-col gap-xs text-sm font-bold">
          Slug
          <input
            className={inputCls}
            value={slug}
            onChange={(e) => {
              setSlugTouched(true);
              setSlug(e.target.value);
            }}
            required
          />
        </label>
        {formError && (
          <p role="alert" className="text-sm font-bold">
            {formError === "slug-taken" ? (
              "That slug is taken"
            ) : formError === "unauth" ? (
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
        <button
          type="submit"
          disabled={submitting}
          className="self-start rounded-pill bg-accent px-lg py-xs font-bold text-light hover:bg-accent-hover disabled:opacity-60"
        >
          {submitting ? "Creating..." : "Create organization"}
        </button>
      </form>
    </main>
  );
}
