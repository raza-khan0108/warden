import { API } from "../lib/api";

export default function Home() {
  return (
    <main className="mx-auto flex min-h-screen max-w-xl flex-col justify-center gap-lg p-xl">
      <section className="rounded-card bg-bg-dark p-xl text-light">
        <h1 className="text-4xl font-bold tracking-tight">Warden</h1>
        <p className="mt-sm">Index your repos, ask architecture questions, review PRs.</p>
        <a
          href={`${API}/auth/github/login`}
          className="mt-lg inline-block rounded-pill bg-accent px-xl py-sm font-bold text-light hover:bg-accent-hover"
        >
          Sign in with GitHub
        </a>
      </section>
    </main>
  );
}
