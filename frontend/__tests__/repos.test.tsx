import { afterEach, beforeEach, describe, expect, test, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import ReposPage from "../app/orgs/[orgId]/repos/page";
import { API } from "../lib/api";

const B = `${API}/orgs/o1`;
type Resp = { status: number; body?: unknown };
const r = (status: number, body?: unknown): Resp => ({ status, body });

const job = (o: Record<string, unknown> = {}) => ({
  id: "j1",
  kind: "full",
  status: "completed",
  error: null,
  attempts: 1,
  created_at: "2026-01-01T00:00:00Z",
  started_at: "2026-01-01T00:00:01Z",
  finished_at: "2026-01-01T00:01:00Z",
  ...o,
});
const repo = (o: Record<string, unknown> = {}) => ({
  id: "r1",
  github_repo_id: 11,
  full_name: "acme/api",
  default_branch: "main",
  index_status: "ready",
  last_indexed_sha: "abcdef1234567890",
  document_count: 12,
  chunk_count: 34,
  last_job: job(),
  created_at: "2026-01-01T00:00:00Z",
  ...o,
});
const jobOut = (o: Record<string, unknown> = {}) => ({
  ...job(),
  repository_id: "r1",
  repo_full_name: "acme/api",
  payload: {},
  ...o,
});

/** Route table keyed by "METHOD url"; values may be a Resp or a queue of Resps (last repeats). */
function setup(routes: Record<string, Resp | Resp[]>) {
  const f = vi.fn(async (url: string, init?: { method?: string }) => {
    const key = `${init?.method ?? "GET"} ${url}`;
    let v = routes[key];
    if (Array.isArray(v)) v = v.length > 1 ? v.shift()! : v[0];
    if (!v) v = routes[`${init?.method ?? "GET"} ${url.split("?")[0]}`] as Resp;
    if (!v) throw new Error(`unmocked ${key}`);
    return { ok: v.status < 400, status: v.status, json: async () => v.body };
  });
  vi.stubGlobal("fetch", f);
  return f;
}
const orgs = (role: string) => r(200, [{ id: "o1", name: "Acme", role }]);
const base = (role: string, repos: unknown[], jobs: unknown[] = []) => ({
  [`GET ${API}/orgs`]: orgs(role),
  [`GET ${B}/repos`]: r(200, repos),
  [`GET ${B}/jobs?limit=20`]: r(200, jobs),
});
const page = () => render(<ReposPage params={{ orgId: "o1" }} />);

beforeEach(() => vi.restoreAllMocks());
afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

describe("ReposPage", () => {
  test("renders repos with status, short sha, counts, last job", async () => {
    setup(
      base("owner", [
        repo(),
        repo({
          id: "r2",
          full_name: "acme/web",
          index_status: "failed",
          last_indexed_sha: null,
          last_job: job({ id: "j2", status: "failed", error: "clone exploded", attempts: 3 }),
        }),
      ]),
    );
    page();
    expect(await screen.findByText("acme/api")).toBeTruthy();
    expect(screen.getByText("12 docs · 34 chunks · indexed abcdef1")).toBeTruthy();
    expect(screen.getByText("12 docs · 34 chunks")).toBeTruthy(); // no sha yet, no "indexed"
    expect(document.querySelector('[data-variant="active"]')).not.toBeNull();
    expect(document.querySelector('[data-variant="failed"]')).not.toBeNull();
    expect(screen.getByText(/clone exploded/).className).toContain("text-danger");
    expect(screen.getByRole("link", { name: /organizations/i }).getAttribute("href")).toBe("/orgs");
  });

  test("maps pending and indexing to pending variant", async () => {
    setup(
      base("owner", [
        repo({ index_status: "pending" }),
        repo({ id: "r2", full_name: "acme/b", index_status: "indexing" }),
      ]),
    );
    page();
    await screen.findByText("acme/b");
    const pills = Array.from(document.querySelectorAll("li [data-variant]")).filter((e) =>
      ["pending", "indexing"].includes(e.textContent ?? ""),
    );
    expect(pills).toHaveLength(2);
    pills.forEach((p) => expect(p.getAttribute("data-variant")).toBe("pending"));
  });

  test("owner sees actions, member does not", async () => {
    setup(base("owner", [repo()]));
    page();
    await screen.findByText("acme/api");
    await waitFor(() => expect(screen.getAllByRole("button", { name: /connect repo/i }).length).toBeGreaterThan(0));
    expect(screen.getByRole("button", { name: "Re-index acme/api" })).toBeTruthy();
    cleanup();
    setup(base("member", [repo()]));
    page();
    await screen.findByText("acme/api");
    await new Promise((x) => setTimeout(x, 20));
    expect(screen.queryByRole("button", { name: /connect repo/i })).toBeNull();
    expect(screen.queryByRole("button", { name: /re-index/i })).toBeNull();
  });

  test("empty state", async () => {
    setup(base("owner", []));
    page();
    expect(await screen.findByText("No repositories yet")).toBeTruthy();
    expect(screen.getByText("No jobs yet")).toBeTruthy();
  });

  test("401 shows signed-out state", async () => {
    setup({
      [`GET ${API}/orgs`]: r(401),
      [`GET ${B}/repos`]: r(401),
      [`GET ${B}/jobs?limit=20`]: r(401),
    });
    page();
    expect(await screen.findByText("Sign in to see your repositories.")).toBeTruthy();
    expect(screen.getByRole("link", { name: /sign in with github/i }).getAttribute("href")).toBe(
      `${API}/auth/github/login`,
    );
  });

  test("server error shows error text", async () => {
    setup({
      ...base("owner", []),
      [`GET ${B}/repos`]: r(500),
    });
    page();
    expect(await screen.findByText(/could not load repositories/i)).toBeTruthy();
  });

  test("409 on repos shows GitHub not connected with install link", async () => {
    setup({ ...base("owner", []), [`GET ${B}/repos`]: r(409) });
    page();
    expect(await screen.findByText("GitHub not connected")).toBeTruthy();
    await waitFor(() =>
      expect(screen.getByRole("link", { name: "Install GitHub App" }).getAttribute("href")).toBe(
        `${B}/github/install`,
      ),
    );
  });

  test("jobs section lists jobs with errors", async () => {
    setup(
      base("owner", [repo()], [jobOut({ status: "failed", error: "boom", id: "j9", attempts: 2 })]),
    );
    page();
    const row = await screen.findByTestId("job-row");
    expect(within(row).getByText("Full index")).toBeTruthy();
    expect(within(row).queryByText("api")).toBeNull(); // single repo: no repo name
    expect(within(row).getByText("boom").className).toContain("text-danger");
    expect(within(row).getByText("retried 2×")).toBeTruthy();
    expect(within(row).getByText("took 59 s")).toBeTruthy();
    expect(row.querySelector('[data-variant="failed"]')).not.toBeNull();
  });

  test("jobs: repo name only with several repos, attempts hidden at 1, exact time in title", async () => {
    setup(base("owner", [repo(), repo({ id: "r2", full_name: "acme/web" })], [jobOut()]));
    page();
    const row = await screen.findByTestId("job-row");
    expect(within(row).getByText("api")).toBeTruthy();
    expect(within(row).queryByText(/retried/)).toBeNull();
    expect(row.querySelector("time")?.getAttribute("title")).toBeTruthy();
    expect(within(row).getByText("Full index").getAttribute("title")).toMatch(/every file/);
  });

  test("jobs: show 5 by default with Show all / Show fewer toggle", async () => {
    const jobs = Array.from({ length: 8 }, (_, i) => jobOut({ id: `j${i}` }));
    setup(base("owner", [repo()], jobs));
    page();
    await screen.findAllByTestId("job-row");
    expect(screen.getAllByTestId("job-row")).toHaveLength(5);
    fireEvent.click(screen.getByRole("button", { name: "Show all 8" }));
    expect(screen.getAllByTestId("job-row")).toHaveLength(8);
    fireEvent.click(screen.getByRole("button", { name: "Show fewer" }));
    expect(screen.getAllByTestId("job-row")).toHaveLength(5);
  });

  test("jobs: failed row Retry calls re-index; members get no Retry", async () => {
    const f = setup({
      ...base("owner", [repo()], [jobOut({ status: "failed", error: "boom" })]),
      [`POST ${B}/repos/r1/ingest`]: r(202, { job: job({ status: "queued" }) }),
    });
    page();
    fireEvent.click(await screen.findByRole("button", { name: /^Retry Full index/ }));
    await waitFor(() =>
      expect(f).toHaveBeenCalledWith(`${B}/repos/r1/ingest`, expect.objectContaining({ method: "POST" })),
    );
    cleanup();
    setup(base("member", [repo()], [jobOut({ status: "failed", error: "boom" })]));
    page();
    await screen.findByText("boom");
    await new Promise((x) => setTimeout(x, 20));
    expect(screen.queryByRole("button", { name: /^Retry/ })).toBeNull();
  });

  test("repo card: chat deep link, diagram link when ready, disabled with hint otherwise", async () => {
    setup(base("owner", [repo(), repo({ id: "r2", full_name: "acme/web", index_status: "pending", last_indexed_sha: null, document_count: 0, chunk_count: 0, last_job: null })]));
    page();
    await screen.findByText("Not indexed yet");
    expect(screen.getByRole("link", { name: "Chat about acme/api" }).getAttribute("href")).toBe("/orgs/o1/chat?repo=r1");
    expect(screen.getByRole("link", { name: "Diagram for acme/api" }).getAttribute("href")).toBe("/orgs/o1/repos/r1/diagram");
    const d = screen.getByRole("button", { name: /Diagram for acme\/web/ }) as HTMLButtonElement;
    expect(d.disabled).toBe(true);
    expect(d.getAttribute("title")).toMatch(/once indexing/);
  });

  test("repo card: indexing shows busy progress and disables Re-index", async () => {
    setup(base("owner", [repo({ index_status: "indexing" })], [jobOut({ status: "running" })]));
    page();
    await screen.findByRole("progressbar", { name: "Indexing acme/api" });
    const b = screen.getByRole("button", { name: "Re-index acme/api" }) as HTMLButtonElement;
    expect(b.disabled).toBe(true);
    expect(b.getAttribute("aria-busy")).toBe("true");
  });

  test("header: Connect repo is primary, Chat is ghost; lone repo offers a connect-another tile", async () => {
    setup(base("owner", [repo()]));
    page();
    await screen.findByText("12 docs · 34 chunks · indexed abcdef1");
    const chat = screen.getAllByRole("link", { name: "Chat" })[0];
    expect(chat.className).toContain("border-2");
    expect(screen.getAllByRole("button", { name: /connect repo/i })[0].className).toContain("bg-accent");
    expect(screen.getByRole("button", { name: /Connect another repo/ })).toBeTruthy();
  });

  test("re-index POSTs and 409 shows already running", async () => {
    const f = setup({
      ...base("owner", [repo()]),
      [`POST ${B}/repos/r1/ingest`]: r(409),
    });
    page();
    fireEvent.click(await screen.findByRole("button", { name: "Re-index acme/api" }));
    expect(await screen.findByText("Indexing is already running.")).toBeTruthy();
    expect(f).toHaveBeenCalledWith(
      `${B}/repos/r1/ingest`,
      expect.objectContaining({ method: "POST", credentials: "include" }),
    );
  });

  test("re-index success refetches", async () => {
    const f = setup({
      ...base("owner", [repo()]),
      [`POST ${B}/repos/r1/ingest`]: r(202, { job: job({ status: "queued" }) }),
    });
    page();
    fireEvent.click(await screen.findByRole("button", { name: "Re-index acme/api" }));
    await waitFor(() =>
      expect(f.mock.calls.filter((c) => c[0] === `${B}/repos`).length).toBe(2),
    );
  });
});

describe("Connect repo dialog", () => {
  const gh = [
    { github_repo_id: 11, full_name: "acme/api", default_branch: "main", private: false, connected: true },
    { github_repo_id: 22, full_name: "acme/new", default_branch: "dev", private: true, connected: false },
  ];

  async function open(extra: Record<string, Resp | Resp[]>) {
    const f = setup({ ...base("owner", [repo()]), [`GET ${B}/github/repos`]: r(200, gh), ...extra });
    page();
    await screen.findByText("acme/api");
    const btn = await waitFor(() => {
      const b = screen.getAllByRole("button", { name: /connect repo/i });
      expect(b.length).toBeGreaterThan(0);
      return b[0];
    });
    fireEvent.click(btn);
    await screen.findByRole("dialog");
    return f;
  }

  test("lists GitHub repos, connected ones have no connect button", async () => {
    await open({});
    const dlg = screen.getByRole("dialog");
    await within(dlg).findByText("acme/new");
    expect(within(dlg).queryByRole("button", { name: "Connect acme/api" })).toBeNull();
    expect(within(dlg).getByText("connected")).toBeTruthy();
    expect(within(dlg).getByRole("button", { name: "Connect acme/new" })).toBeTruthy();
  });

  test("success shows success step and highlights the new card", async () => {
    const created = repo({ id: "r2", full_name: "acme/new", index_status: "pending", last_job: null });
    const f = await open({
      [`GET ${B}/repos`]: [r(200, [repo()]), r(200, [repo(), created])],
      [`POST ${B}/repos`]: r(201, { repo: created, job: job({ status: "queued" }) }),
    });
    fireEvent.click(await screen.findByRole("button", { name: "Connect acme/new" }));
    expect(await screen.findByText("acme/new is ready")).toBeTruthy();
    expect(f).toHaveBeenCalledWith(
      `${B}/repos`,
      expect.objectContaining({
        method: "POST",
        body: JSON.stringify({ github_repo_id: 22, full_name: "acme/new", default_branch: "dev" }),
      }),
    );
    expect(document.querySelector('[data-highlight="true"]')).not.toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Do it later" }));
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  test("409 and 422 show errors", async () => {
    await open({ [`POST ${B}/repos`]: [r(409), r(422)] });
    const btn = await screen.findByRole("button", { name: "Connect acme/new" });
    fireEvent.click(btn);
    expect(await screen.findByText("That repository is already connected.")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Connect acme/new" }));
    expect(await screen.findByText(/not available to the GitHub App/)).toBeTruthy();
  });

  test("409 on github/repos shows install link", async () => {
    await open({ [`GET ${B}/github/repos`]: r(409) });
    const dlg = screen.getByRole("dialog");
    const link = await within(dlg).findByRole("link", { name: "Install GitHub App" });
    expect(link.getAttribute("href")).toBe(`${B}/github/install`);
  });
});

describe("polling", () => {
  test("polls while a job is running and stops once completed", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: false });
    const f = setup({
      [`GET ${API}/orgs`]: orgs("owner"),
      [`GET ${B}/repos`]: [
        r(200, [repo({ index_status: "indexing" })]),
        r(200, [repo({ index_status: "indexing" })]),
        r(200, [repo({ index_status: "ready" })]),
      ],
      [`GET ${B}/jobs?limit=20`]: [
        r(200, [jobOut({ status: "running" })]),
        r(200, [jobOut({ status: "running" })]),
        r(200, [jobOut({ status: "completed" })]),
      ],
    });
    const count = () => f.mock.calls.filter((c) => c[0] === `${B}/repos`).length;
    page();
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0);
    });
    expect(count()).toBe(1);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(3000);
    });
    expect(count()).toBe(2);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(3000);
    });
    expect(count()).toBe(3);
    expect(screen.getByText("ready")).toBeTruthy();
    await act(async () => {
      await vi.advanceTimersByTimeAsync(15000);
    });
    expect(count()).toBe(3);
  });

  test("does not poll when nothing is running, and cleans up on unmount", async () => {
    vi.useFakeTimers();
    const f = setup(base("owner", [repo()], [jobOut()]));
    const { unmount } = page();
    await act(async () => {
      await vi.advanceTimersByTimeAsync(10000);
    });
    expect(f.mock.calls.filter((c) => c[0] === `${B}/repos`).length).toBe(1);
    unmount();
  });

  test("unmount stops an active poll", async () => {
    vi.useFakeTimers();
    const f = setup(base("owner", [repo({ index_status: "indexing" })], [jobOut({ status: "queued" })]));
    const { unmount } = page();
    await act(async () => {
      await vi.advanceTimersByTimeAsync(3000);
    });
    const n = f.mock.calls.length;
    unmount();
    await act(async () => {
      await vi.advanceTimersByTimeAsync(10000);
    });
    expect(f.mock.calls.length).toBe(n);
  });
});
