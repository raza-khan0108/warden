"use client";

import { useEffect, useState } from "react";
import { API } from "../lib/api";
import { savePendingRepo } from "../lib/pendingRepo";
import { RepoUrlForm } from "./RepoUrlForm";
import { ButtonLink } from "./Button";

/** Hero call to action. Stores the pasted URL, then sends the visitor to /home (signed in) or /login. */
export function LandingHero({
  navigate = (to: string) => window.location.assign(to),
}: {
  navigate?: (to: string) => void;
}) {
  const [signedIn, setSignedIn] = useState<boolean | null>(null);

  useEffect(() => {
    let live = true;
    // Plain fetch: a 401 here is normal for visitors and must not trigger apiFetch's redirect.
    fetch(`${API}/me/workspace`, { credentials: "include" })
      .then((r) => live && setSignedIn(r.ok))
      .catch(() => live && setSignedIn(false));
    return () => {
      live = false;
    };
  }, []);

  return (
    <div className="flex w-full max-w-xl flex-col gap-md">
      <RepoUrlForm
        tone="dark"
        submitLabel="Try it"
        hint="Public repositories only. No setup needed."
        onSubmit={(repo) => {
          savePendingRepo(repo.url);
          navigate(signedIn ? "/home" : "/login");
        }}
      />
      {signedIn && (
        <div>
          <ButtonLink href="/home" variant="ghost">
            Go to your repos
          </ButtonLink>
        </div>
      )}
      {signedIn === false && (
        <p className="text-sm text-muted-dark">
          Already have an account?{" "}
          <a href="/login" className="font-bold text-light underline">
            Sign in
          </a>
        </p>
      )}
    </div>
  );
}
