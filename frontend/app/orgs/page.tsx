"use client";

import { useEffect, useState } from "react";
import { API } from "../../lib/api";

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
    </main>
  );
}
