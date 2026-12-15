import { afterEach, beforeEach, describe, expect, test, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import ReposPage from "../app/orgs/[orgId]/repos/page";
import { API } from "../lib/api";

const B = `${API}/orgs/o1`;
type Resp = { status: number; body?: unknown };
const r = (status: number, body?: unknown): Resp => ({ status, body });
const repo = (o: Record<string, unknown> = {}) => ({
  id: "r1",
  github_repo_id: 11,
  full_name: "acme/api",
  default_branch: "main",
  index_status: "ready",
  last_indexed_sha: "abcdef1234567890",
  auto_review_prs: false,
  document_count: 1,
  chunk_count: 2,
  last_job: null,
  created_at: "2026-01-01T00:00:00Z",
  ...o,
});
const review = (o: Record<string, unknown> = {}) => ({
  id: "v1",
  repository_id: "r1",
  pr_number: 7,
  head_sha: "a".repeat(40),
  status: "skipped",
  trigger: "manual",
  agent_run_id: null,
  tool_call_id: null,
  findings: [],
  skip_reason: "diff too large",
  created_at: "2026-01-01T00:00:00Z",
  updated_at: "2026-01-01T00:00:00Z",
  ...o,
});

function setup(extra: Record<string, Resp> = {}, role = "owner") {
  const routes: Record<string, Resp> = {
    [`GET ${API}/orgs`]: r(200, [{ id: "o1", name: "Acme", role }]),
    [`GET ${B}/repos`]: r(200, [repo()]),
    [`GET ${B}/jobs?limit=20`]: r(200, []),
    [`GET ${B}/approvals?status=pending`]: r(200, [{}, {}]),
    [`GET ${B}/repos/r1/reviews?limit=5`]: r(200, [review()]),
    ...extra,
  };
  const f = vi.fn(async (url: string, init?: { method?: string }) => {
    const v = routes[`${init?.method ?? "GET"} ${url}`];
    if (!v) throw new Error(`unmocked ${url}`);
    return { ok: v.status < 400, status: v.status, json: async () => v.body };
  });
  vi.stubGlobal("fetch", f);
  return f;
}
beforeEach(() => vi.restoreAllMocks());
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});
const page = () => render(<ReposPage params={{ orgId: "o1" }} />);

describe("repos: PR review controls", () => {
  test("toggle is optimistic and PATCHes auto_review_prs", async () => {
    const f = setup({ [`PATCH ${B}/repos/r1`]: r(200, repo({ auto_review_prs: true })) });
    page();
    const sw = (await screen.findByRole("switch", { name: /auto-review prs in acme\/api/i })) as HTMLInputElement;
    expect(sw.checked).toBe(false);
    fireEvent.click(sw);
    expect(sw.checked).toBe(true);
    await waitFor(() => expect(f.mock.calls.some((c) => (c[1] as { method?: string })?.method === "PATCH")).toBe(true));
    const c = f.mock.calls.find((c) => (c[1] as { method?: string })?.method === "PATCH")!;
    expect(JSON.parse((c[1] as { body: string }).body)).toEqual({ auto_review_prs: true });
    expect(sw.checked).toBe(true);
  });

  test("toggle rolls back and shows an error on failure", async () => {
    setup({ [`PATCH ${B}/repos/r1`]: r(500) });
    page();
    const sw = (await screen.findByRole("switch")) as HTMLInputElement;
    fireEvent.click(sw);
    expect(sw.checked).toBe(true);
    const err = await screen.findByText(/Could not change auto-review \(500\)/);
    expect(err.className).toContain("text-danger");
    expect(sw.checked).toBe(false);
  });

  test("member sees no toggle", async () => {
    setup({}, "member");
    page();
    await screen.findByText("acme/api");
    expect(screen.queryByRole("switch")).toBeNull();
    expect(screen.queryByRole("link", { name: /approvals/i })).toBeNull();
  });

  test("owner sees Approvals link with pending count", async () => {
    setup();
    page();
    const link = await screen.findByRole("link", { name: /approvals/i });
    expect(link.getAttribute("href")).toBe("/orgs/o1/approvals");
    await waitFor(() => expect(link.textContent).toContain("2"));
  });

  test("Review PR # posts and shows the returned status", async () => {
    const f = setup({ [`POST ${B}/repos/r1/pulls/12/review`]: r(202, review({ pr_number: 12, status: "queued", skip_reason: null })) });
    page();
    fireEvent.click(await screen.findByRole("button", { name: /review a pr in acme\/api/i }));
    const d = await screen.findByRole("dialog");
    const submit = within(d).getByRole("button", { name: "Review PR" }) as HTMLButtonElement;
    expect(submit.disabled).toBe(true);
    fireEvent.change(within(d).getByLabelText("PR number"), { target: { value: "12" } });
    fireEvent.click(submit);
    expect(await within(d).findByText("PR #12")).toBeTruthy();
    expect(within(d).getByText("queued")).toBeTruthy();
    expect(f.mock.calls.filter((c) => (c[1] as { method?: string })?.method === "POST")).toHaveLength(1);
  });

  test("Review PR # shows 404 in danger text", async () => {
    setup({ [`POST ${B}/repos/r1/pulls/99/review`]: r(404) });
    page();
    fireEvent.click(await screen.findByRole("button", { name: /review a pr in/i }));
    const d = await screen.findByRole("dialog");
    fireEvent.change(within(d).getByLabelText("PR number"), { target: { value: "99" } });
    fireEvent.click(within(d).getByRole("button", { name: "Review PR" }));
    expect((await within(d).findByText(/Pull request not found/)).className).toContain("text-danger");
  });

  test("recent reviews list shows status pill and skip reason", async () => {
    setup();
    page();
    const list = await screen.findByTestId("reviews");
    expect(within(list).getByText("acme/api#7")).toBeTruthy();
    expect(within(list).getByText("diff too large")).toBeTruthy();
    expect(within(list).getByText("skipped")).toBeTruthy();
  });
});
