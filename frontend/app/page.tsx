import { API } from "../lib/api";
import { ButtonLink } from "../components/Button";

export default function Home() {
  return (
    <main className="mx-auto flex min-h-screen max-w-md flex-col items-center justify-center gap-lg bg-bg-cream p-xl text-center text-ink">
      <div className="flex h-40 w-40 items-center justify-center rounded-panel bg-bg-dark">
        <svg viewBox="0 0 24 24" className="h-20 w-20 text-accent" aria-hidden="true">
          <path fill="currentColor" d="M12 2l2.5 7.5L22 12l-7.5 2.5L12 22l-2.5-7.5L2 12l7.5-2.5z" />
        </svg>
      </div>
      <h1 className="text-5xl font-bold leading-tight tracking-tight">
        Understand your codebase. Ship reviewed changes.
      </h1>
      <p className="text-muted">
        Index your repos, ask architecture questions with citations, and review PRs.
      </p>
      <ButtonLink href={`${API}/auth/github/login`} className="w-full !py-md">
        Sign in with GitHub
      </ButtonLink>
      <p className="text-sm text-muted">Warden only takes approved actions on your repos.</p>
    </main>
  );
}
