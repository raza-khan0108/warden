"use client";

import { useEffect, useRef, useState } from "react";
import { API, apiFetch } from "../../lib/api";
import { DarkHeader } from "../../components/DarkHeader";
import { Panel } from "../../components/Panel";
import { ListRow } from "../../components/ListRow";
import { EmptyRow } from "../../components/EmptyRow";
import { Pill } from "../../components/Pill";
import { Button, ButtonLink } from "../../components/Button";
import { CreateOrgDialog, type CreatedOrg } from "../../components/CreateOrgDialog";

type Org = CreatedOrg;

export default function OrgsPage() {
  const [orgs, setOrgs] = useState<Org[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [signedOut, setSignedOut] = useState(false);
  const [dialogOpen, setDialogOpen] = useState(false);
  const [highlightId, setHighlightId] = useState<Org["id"] | null>(null);
  const timer = useRef<ReturnType<typeof setTimeout>>(undefined);

  useEffect(() => {
    apiFetch(`${API}/orgs`, { credentials: "include" })
      .then((r) => {
        if (r.status === 401) {
          setSignedOut(true);
          return null;
        }
        if (!r.ok) throw new Error(`Request failed (${r.status})`);
        return r.json();
      })
      .then((d) => {
        if (d) setOrgs(d);
      })
      .catch((e: Error) => setError(e.message));
    return () => clearTimeout(timer.current);
  }, []);

  function onCreated(org: Org) {
    setOrgs((prev) => [...(prev ?? []), org]);
    setHighlightId(org.id);
    clearTimeout(timer.current);
    timer.current = setTimeout(() => setHighlightId(null), 2000);
  }

  const canCreate = !signedOut && orgs !== null;

  return (
    <main className="flex min-h-screen w-full flex-col bg-bg-dark">
      <DarkHeader
        title="Your organizations"
        subtitle="Pick an organization or create a new one."
        badge={orgs ? orgs.length : undefined}
        action={
          canCreate && (
            <div className="hidden md:block">
              <Button type="button" onClick={() => setDialogOpen(true)}>
                <span aria-hidden className="mr-xs text-lg leading-none">
                  +
                </span>
                New organization
              </Button>
            </div>
          )
        }
      />
      <Panel>
        {signedOut && (
          <div className="flex flex-col items-start gap-md">
            <p>Sign in to see your organizations.</p>
            <ButtonLink href={`${API}/auth/github/login`}>Sign in with GitHub</ButtonLink>
          </div>
        )}
        {error && <p className="text-danger">Could not load organizations: {error}</p>}
        {!orgs && !error && !signedOut && <p>Loading...</p>}

        {canCreate && orgs.length > 0 && (
          <div className="md:hidden">
            <Button type="button" onClick={() => setDialogOpen(true)} className="w-full">
              <span aria-hidden className="mr-xs text-lg leading-none">
                +
              </span>
              New organization
            </Button>
          </div>
        )}

        {orgs && orgs.length === 0 && (
          <div className="flex flex-col items-center gap-md py-xl text-center">
            <EmptyRow label="No organizations yet" />
            <p className="max-w-sm text-sm text-muted">
              An organization groups your repositories, members and approvals. Create one to get started.
            </p>
            <Button type="button" onClick={() => setDialogOpen(true)}>
              Create your first organization
            </Button>
          </div>
        )}

        {orgs && orgs.length > 0 && (
          <>
            <div className="flex items-baseline gap-sm">
              <h2 className="text-xl font-bold tracking-tight">Organizations</h2>
              <span className="text-sm font-bold text-muted">{orgs.length}</span>
            </div>
            <ul className="grid grid-cols-1 gap-md md:grid-cols-2 xl:grid-cols-3">
              {orgs.map((org) => (
                <li key={org.id}>
                  <ListRow
                    title={org.name}
                    accent={org.name.trim().charAt(0).toUpperCase()}
                    highlight={highlightId === org.id}
                    trailing={
                      <>
                        <Pill variant={org.role}>{org.role}</Pill>
                        <ButtonLink
                          href={`/orgs/${org.id}/repos`}
                          className="!px-lg !py-xs text-sm"
                        >
                          Repositories
                        </ButtonLink>
                        <ButtonLink
                          href={`/orgs/${org.id}/chat`}
                          aria-label={`Chat in ${org.name}`}
                          className="!px-lg !py-xs text-sm"
                        >
                          Chat
                        </ButtonLink>
                        {org.role === "owner" && (
                          <ButtonLink
                            href={`/orgs/${org.id}/approvals`}
                            aria-label={`Approvals in ${org.name}`}
                            className="!px-lg !py-xs text-sm"
                          >
                            Approvals
                          </ButtonLink>
                        )}
                        {org.role === "owner" && (
                          <ButtonLink
                            href={`${API}/orgs/${org.id}/github/install`}
                            className="!px-lg !py-xs text-sm"
                          >
                            Install GitHub App
                          </ButtonLink>
                        )}
                      </>
                    }
                  />
                </li>
              ))}
            </ul>
          </>
        )}
      </Panel>
      {dialogOpen && (
        <CreateOrgDialog onClose={() => setDialogOpen(false)} onCreated={onCreated} />
      )}
    </main>
  );
}
