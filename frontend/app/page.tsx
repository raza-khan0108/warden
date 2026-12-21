import { LandingHero } from "../components/LandingHero";

const FEATURES = [
  {
    title: "Ask with citations",
    body: "Ask how anything works and get answers that link to the exact files and lines they came from.",
  },
  {
    title: "Architecture diagram",
    body: "See how folders and files connect, with an AI overview of what each part does.",
  },
  {
    title: "PR review",
    body: "Get findings ranked by severity on every pull request. Nothing is posted until you approve it.",
  },
];

const STEPS = [
  { n: "1", title: "Paste a link", body: "Any public GitHub repository." },
  { n: "2", title: "Warden indexes it", body: "Code is read and chunked in minutes, read-only." },
  { n: "3", title: "Ask and explore", body: "Chat, browse the diagram, review PRs." },
];

export default function Landing() {
  return (
    <main className="flex min-h-screen w-full flex-col bg-bg-dark text-light">
      <section className="w-full pb-xl pt-xl">
        <div className="mx-auto flex w-full max-w-5xl flex-col gap-lg px-lg">
          <p className="text-lg font-bold tracking-tight text-accent">Warden</p>
          <h1 className="max-w-3xl text-5xl font-bold leading-tight tracking-tight">
            Understand any codebase. Ship reviewed changes.
          </h1>
          <p className="max-w-2xl text-muted-dark">
            Index a repo, ask architecture questions with citations, and review pull requests. Warden is
            read-only and never writes to GitHub without your approval.
          </p>
          <LandingHero />
        </div>
      </section>

      <section className="flex w-full flex-1 flex-col rounded-t-panel bg-bg-panel pb-xl pt-xl text-ink">
        <div className="mx-auto flex w-full max-w-5xl flex-col gap-xl px-lg">
          <ul className="grid grid-cols-1 gap-md md:grid-cols-3">
            {FEATURES.map((f) => (
              <li key={f.title} className="rounded-card bg-bg-card p-lg">
                <h2 className="text-xl font-bold tracking-tight">{f.title}</h2>
                <p className="mt-xs text-sm text-muted">{f.body}</p>
              </li>
            ))}
          </ul>

          <div className="flex flex-col gap-md">
            <h2 className="text-2xl font-bold tracking-tight">How it works</h2>
            <ol className="grid grid-cols-1 gap-md md:grid-cols-3">
              {STEPS.map((s) => (
                <li key={s.n} className="flex items-start gap-md">
                  <span
                    aria-hidden
                    className="flex h-8 w-8 shrink-0 items-center justify-center rounded-pill bg-accent text-sm font-bold text-light"
                  >
                    {s.n}
                  </span>
                  <div>
                    <h3 className="font-bold">{s.title}</h3>
                    <p className="text-sm text-muted">{s.body}</p>
                  </div>
                </li>
              ))}
            </ol>
          </div>

          <footer className="flex flex-wrap items-center justify-between gap-sm border-t border-line pt-md text-sm text-muted">
            <span>Warden. Read-only by default, approval for every write.</span>
            <a href="/login" className="font-bold text-ink underline">
              Sign in
            </a>
          </footer>
        </div>
      </section>
    </main>
  );
}
