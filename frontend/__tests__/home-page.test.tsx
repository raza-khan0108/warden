import { afterEach, beforeEach, describe, expect, test, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import HomePage from "../app/home/page";
import Loading from "../app/home/loading";
import { API } from "../lib/api";

const O = "org1";
const res = (status: number, body?: unknown) => ({ ok: status < 400, status, json: async () => body });
const repo = (over: Record<string, unknown> = {}) => ({
  id: "r1",
  github_repo_id: 1,
  full_name: "pallets/click",
  default_branch: "main",
  index_status: "ready",
  last_indexed_sha: "abcdef1234",
  document_count: 3,
  chunk_count: 9,
  last_job: null,
  created_at: "2026-01-01T00:00:00Z",
  source: "public_url",
  ...over,
});

type Routes = Record<string, (init?: RequestInit) => unknown>;
function mock(routes: Routes) {
  const f = vi.fn(async (url: string, init?: RequestInit) => {
    const key = `${init?.method ?? "GET"} ${String(url).replace(API, "")}`;
    const h = routes[key];
    if (!h) throw new Error(`unmocked ${key}`);
    return h(init);
  });
  vi.stubGlobal("fetch", f);
  return f;
}
const base: Routes = { "GET /me/workspace": () => res(200, { org_id: O }) };
const posts = (f: ReturnType<typeof mock>) =>
  f.mock.calls.filter((c) => (c[1] as RequestInit | undefined)?.method === "POST");

beforeEach(() => sessionStorage.clear());
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

const input = () => screen.getByLabelText("Paste a GitHub repo link") as HTMLInputElement;
const paste = (v: string) => {
  fireEvent.change(input(), { target: { value: v } });
  fireEvent.submit(input().closest("form")!);
};

describe("HomePage", () => {
  test("loading shows skeleton, loading.tsx too", async () => {
    mock({ ...base, [`GET /orgs/${O}/repos`]: () => new Promise(() => {}) });
    render(<HomePage />);
    expect(screen.getByRole("status", { name: /loading repositories/i })).toBeTruthy();
    cleanup();
    render(<Loading />);
    expect(screen.getByRole("status", { name: /loading repositories/i })).toBeTruthy();
  });

  test("empty state shows EmptyRow, examples, private link", async () => {
    mock({ ...base, [`GET /orgs/${O}/repos`]: () => res(200, []) });
    render(<HomePage />);
    expect(await screen.findByText("No repositories yet")).toBeTruthy();
    expect(screen.getByRole("button", { name: "pallets/click" })).toBeTruthy();
    expect(screen.getByRole("link", { name: /private repo/i }).getAttribute("href")).toBe(`${API}/orgs/${O}/github/install`);
    expect(document.body.textContent).not.toMatch(/organization/i);
  });

  test("example click shows optimistic Indexing card then real card", async () => {
    let resolve!: (v: unknown) => void;
    const f = mock({
      ...base,
      [`GET /orgs/${O}/repos`]: () => res(200, []),
      [`POST /orgs/${O}/repos/from-url`]: () => new Promise((r) => (resolve = r)),
    });
    render(<HomePage />);
    fireEvent.click(await screen.findByRole("button", { name: "pallets/click" }));
    expect(await screen.findByTestId("optimistic-card")).toBeTruthy();
    expect(screen.getByText("Indexing...")).toBeTruthy();
    resolve(res(201, { repo: repo({ index_status: "indexing" }), job: {} }));
    await waitFor(() => expect(screen.queryByTestId("optimistic-card")).toBeNull());
    expect(screen.getAllByTestId("repo-card")).toHaveLength(1);
    expect(JSON.parse((posts(f)[0][1] as RequestInit).body as string)).toEqual({ url: "https://github.com/pallets/click" });
  });

  test("invalid input shows inline error without calling the API", async () => {
    const f = mock({ ...base, [`GET /orgs/${O}/repos`]: () => res(200, [repo()]) });
    render(<HomePage />);
    await screen.findByTestId("repo-card");
    paste("not a url");
    expect((await screen.findByRole("alert")).textContent).toMatch(/spaces|github/i);
    expect(posts(f)).toHaveLength(0);
  });

  test("422 shows the server detail", async () => {
    mock({
      ...base,
      [`GET /orgs/${O}/repos`]: () => res(200, [repo()]),
      [`POST /orgs/${O}/repos/from-url`]: () => res(422, { detail: "Only public GitHub repositories can be added by link." }),
    });
    render(<HomePage />);
    await screen.findByTestId("repo-card");
    paste("a/private");
    expect((await screen.findByRole("alert")).textContent).toMatch(/Only public GitHub repositories/);
  });

  test("409 highlights the existing card", async () => {
    mock({
      ...base,
      [`GET /orgs/${O}/repos`]: () => res(200, [repo()]),
      [`POST /orgs/${O}/repos/from-url`]: () => res(409, { detail: "dup" }),
    });
    render(<HomePage />);
    await screen.findByTestId("repo-card");
    paste("pallets/click");
    await waitFor(() => expect(screen.getByTestId("repo-card").dataset.highlight).toBe("true"));
    expect(screen.getByRole("alert").textContent).toMatch(/already connected/);
  });

  test("429 shows limit message", async () => {
    mock({
      ...base,
      [`GET /orgs/${O}/repos`]: () => res(200, [repo()]),
      [`POST /orgs/${O}/repos/from-url`]: () => res(429, {}),
    });
    render(<HomePage />);
    await screen.findByTestId("repo-card");
    paste("a/b");
    expect((await screen.findByRole("alert")).textContent).toMatch(/limit/i);
  });

  test("list error renders an alert", async () => {
    mock({ ...base, [`GET /orgs/${O}/repos`]: () => res(500) });
    render(<HomePage />);
    expect((await screen.findByText(/could not load repositories/i)).textContent).toMatch(/500/);
  });

  test("signed-out paste flow: pending URL is auto-connected once after returning", async () => {
    sessionStorage.setItem("warden.pendingRepoUrl", "https://github.com/pallets/click");
    const f = mock({
      ...base,
      [`GET /orgs/${O}/repos`]: () => res(200, []),
      [`POST /orgs/${O}/repos/from-url`]: () => res(201, { repo: repo(), job: {} }),
    });
    render(<HomePage />);
    await waitFor(() => expect(screen.getAllByTestId("repo-card")).toHaveLength(1));
    expect(posts(f)).toHaveLength(1);
    expect(sessionStorage.getItem("warden.pendingRepoUrl")).toBeNull();
  });

  test("401 on workspace sends to /login", async () => {
    const assign = vi.fn();
    vi.spyOn(window, "location", "get").mockReturnValue({ assign } as unknown as Location);
    mock({ "GET /me/workspace": () => res(401) });
    render(<HomePage />);
    await waitFor(() => expect(assign).toHaveBeenCalledWith("/login"));
  });
});
