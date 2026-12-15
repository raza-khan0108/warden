import { afterEach, beforeEach, describe, expect, test, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import ApprovalsPage from "../app/orgs/[orgId]/approvals/page";
import { API } from "../lib/api";

const B = `${API}/orgs/o1/approvals`;
type Resp = { status: number; body?: unknown };
const r = (status: number, body?: unknown): Resp => ({ status, body });

const call = (o: Record<string, unknown> = {}) => ({
  id: "c1",
  tool: "post_pr_comment",
  risk: "write",
  status: "pending_approval",
  args: { repo: "acme/api", number: 12, body: "Hello <b>team</b>" },
  result: null,
  error: null,
  repository_id: "r1",
  agent_run_id: null,
  requested_by: null,
  created_at: new Date().toISOString(),
  expires_at: null,
  decided_at: null,
  executed_at: null,
  decision: null,
  decided_by: null,
  decision_reason: null,
  ...o,
});
const ctx = (o: Record<string, unknown> = {}) => ({
  tool_call_id: "c1",
  repo_full_name: "acme/api",
  pr_number: 12,
  pr_url: "https://github.com/acme/api/pull/12",
  comment_body: "Hello <b>team</b>",
  review: {
    id: "v1",
    repository_id: "r1",
    pr_number: 12,
    head_sha: "a".repeat(40),
    status: "awaiting_approval",
    trigger: "manual",
    tool_call_id: "c1",
    findings: [
      { severity: "low", category: "tests", path: "a.py", line: 3, title: "Add test", detail: "d1" },
      { severity: "high", category: "security", path: "b.py", line: null, title: "SQL <i>injection</i>", detail: "d2" },
    ],
    skip_reason: null,
    agent_run_id: null,
    created_at: "2026-01-01T00:00:00Z",
    updated_at: "2026-01-01T00:00:00Z",
  },
  diff: "@@ -1 +1 @@\n-a\n+b",
  diff_source: "stored",
  diff_truncated: false,
  ...o,
});

function setup(routes: Record<string, Resp | Resp[]>) {
  const f = vi.fn(async (url: string, init?: { method?: string }) => {
    const key = `${init?.method ?? "GET"} ${url}`;
    let v = routes[key];
    if (Array.isArray(v)) v = v.length > 1 ? v.shift()! : v[0];
    if (!v) throw new Error(`unmocked ${key}`);
    return { ok: v.status < 400, status: v.status, json: async () => v.body };
  });
  vi.stubGlobal("fetch", f);
  return f;
}
const base = (extra: Record<string, Resp | Resp[]> = {}) => ({
  [`GET ${API}/orgs`]: r(200, [{ id: "o1", name: "Acme", role: "owner" }]),
  [`GET ${B}?status=pending`]: r(200, [call()]),
  [`GET ${B}/c1/context`]: r(200, ctx()),
  ...extra,
});
const page = () => render(<ApprovalsPage params={{ orgId: "o1" }} />);
const posts = (f: ReturnType<typeof setup>) => f.mock.calls.filter((c) => (c[1] as { method?: string } | undefined)?.method === "POST");

beforeEach(() => vi.restoreAllMocks());
afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

async function openRow() {
  fireEvent.click(await screen.findByRole("button", { name: /Review: Comment on acme\/api#12/ }));
  return await screen.findByRole("dialog");
}

describe("ApprovalsPage", () => {
  test("lists pending with title, status pill and severity accent", async () => {
    setup(base());
    page();
    expect(await screen.findByText("Comment on acme/api#12")).toBeTruthy();
    expect(document.querySelector('li [data-variant="pending"]')).not.toBeNull();
    await waitFor(() => expect(document.querySelector(".bg-danger.text-light")?.textContent).toBe("High"));
  });

  test("opening the dialog does not approve; default focus is Cancel; body is escaped text", async () => {
    const f = setup(base());
    page();
    const d = await openRow();
    expect(posts(f)).toHaveLength(0);
    expect(within(d).getByRole("button", { name: "Cancel" })).toBe(document.activeElement);
    const body = await within(d).findByTestId("comment-body");
    expect(body.textContent).toBe("Hello <b>team</b>");
    expect(body.querySelector("b")).toBeNull();
    expect(within(d).getByText("SQL <i>injection</i>")).toBeTruthy();
    expect(within(d).getByRole("link", { name: /open acme\/api#12 on github/i }).getAttribute("rel")).toContain("noopener");
    expect(within(d).getByRole("button", { name: "Approve: post to acme/api#12" })).toBeTruthy();
    expect(within(d).getByText(/posts this comment to acme\/api#12/)).toBeTruthy();
  });

  test("approve posts once to the approve endpoint and shows success", async () => {
    const f = setup(
      base({ [`POST ${B}/c1/approve`]: r(200, call({ status: "executed", result: { html_url: "https://github.com/x#c" } })) }),
    );
    page();
    const d = await openRow();
    const btn = within(d).getByRole("button", { name: /Approve: post to/ });
    fireEvent.click(btn);
    fireEvent.click(btn);
    expect(await screen.findByText("Posted to acme/api#12")).toBeTruthy();
    expect(posts(f)).toHaveLength(1);
    expect(posts(f)[0][0]).toBe(`${B}/c1/approve`);
    fireEvent.click(screen.getByRole("button", { name: "Back to approvals" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(screen.queryByText("Comment on acme/api#12")).toBeNull();
  });

  test("reject sends the reason", async () => {
    const f = setup(base({ [`POST ${B}/c1/reject`]: r(200, call({ status: "rejected", decision: "reject" })) }));
    page();
    const d = await openRow();
    fireEvent.change(within(d).getByLabelText(/reason for rejecting/i), { target: { value: " too noisy " } });
    fireEvent.click(within(d).getByRole("button", { name: "Reject" }));
    expect(await screen.findByText(/Rejected: nothing was posted/)).toBeTruthy();
    expect(posts(f)).toHaveLength(1);
    expect(posts(f)[0][0]).toBe(`${B}/c1/reject`);
    expect(JSON.parse((posts(f)[0][1] as { body: string }).body)).toEqual({ reason: "too noisy" });
  });

  test("409 is shown in danger text and the dialog stays open", async () => {
    setup(base({ [`POST ${B}/c1/approve`]: r(409) }));
    page();
    const d = await openRow();
    fireEvent.click(within(d).getByRole("button", { name: /Approve: post to/ }));
    const alert = await within(d).findByText(/already decided or has expired/);
    expect(alert.className).toContain("text-danger");
    expect(screen.getByRole("dialog")).toBeTruthy();
  });

  test("member (403) sees the owner-only state", async () => {
    setup({ [`GET ${API}/orgs`]: r(200, [{ id: "o1", name: "Acme", role: "member" }]), [`GET ${B}?status=pending`]: r(403) });
    page();
    expect(await screen.findByTestId("owner-only")).toBeTruthy();
    expect(screen.getByText(/Only the organization owner/)).toBeTruthy();
    expect(screen.queryByRole("tablist")).toBeNull();
  });

  test("empty pending state", async () => {
    setup(base({ [`GET ${B}?status=pending`]: r(200, []) }));
    page();
    expect(await screen.findByText("Nothing waiting for approval")).toBeTruthy();
  });

  test("Decided tab lists non-pending calls", async () => {
    setup(
      base({
        [`GET ${B}`]: r(200, [call(), call({ id: "c2", status: "executed", args: { repo: "acme/web", number: 3, body: "x" } })]),
        [`GET ${B}/c2/context`]: r(200, ctx({ tool_call_id: "c2" })),
      }),
    );
    page();
    await screen.findByText("Comment on acme/api#12");
    fireEvent.click(screen.getByRole("tab", { name: "Decided" }));
    expect(await screen.findByText("Comment on acme/web#3")).toBeTruthy();
    expect(screen.queryByText("Comment on acme/api#12")).toBeNull();
  });

  test("polling every 10 s does not duplicate requests", async () => {
    vi.useFakeTimers();
    const f = setup(base());
    page();
    const lists = () => f.mock.calls.filter((c) => c[0] === `${B}?status=pending`).length;
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0);
    });
    expect(lists()).toBe(1);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(9000);
    });
    expect(lists()).toBe(1);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1000);
    });
    expect(lists()).toBe(2);
    // context for a row is fetched once, not per poll
    expect(f.mock.calls.filter((c) => c[0] === `${B}/c1/context`).length).toBe(1);
  });
});
