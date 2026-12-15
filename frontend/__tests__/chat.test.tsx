import { afterEach, beforeEach, describe, expect, test, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import ChatPage from "../app/orgs/[orgId]/chat/page";
import { API } from "../lib/api";

const B = `${API}/orgs/o1`;
const enc = new TextEncoder();
const frame = (e: string, d: unknown) => `event: ${e}\ndata: ${JSON.stringify(d)}\n\n`;
const cit = {
  path: "api/github.py",
  sha: "abcdef1234567890",
  start_line: 5,
  end_line: 7,
  repository_id: "r1",
  repo: "acme/api",
  chunk_id: "k1",
};
const fileOut = (o = {}) => ({
  path: "api/github.py",
  sha: cit.sha,
  content: "l1\nl2\nl3\nl4\nl5\nl6\nl7\nl8",
  language: "python",
  line_count: 8,
  stale: false,
  repo: "acme/api",
  ...o,
});
const blameOut = {
  path: "api/github.py",
  sha: cit.sha,
  cached: false,
  ranges: [
    { start_line: 1, end_line: 4, author: "Ann", login: "ann", date: "2026-01-01T00:00:00Z", commit_sha: "1111111aaaa", message_summary: "init" },
    { start_line: 5, end_line: 8, author: "Bob", login: null, date: "2026-02-01T00:00:00Z", commit_sha: "2222222bbbb", message_summary: "fix" },
  ],
};

type Routes = {
  chat?: (init: { signal: AbortSignal; body: string }) => Response | Promise<Response> | { ok: boolean; status: number; json?: () => Promise<unknown>; body?: ReadableStream<Uint8Array> };
  file?: () => unknown;
  blame?: Array<() => unknown>;
  history?: () => unknown;
  detail?: (url: string) => unknown;
};
function setup(r: Routes) {
  const blames = [...(r.blame ?? [])];
  const f = vi.fn(async (url: string, init?: { method?: string; signal: AbortSignal; body: string }) => {
    const json = (status: number, body: unknown) => ({ ok: status < 400, status, json: async () => body });
    if (url === `${B}/repos`) return json(200, [{ id: "r1", full_name: "acme/api" }]);
    if (url === `${B}/conversations`) return r.history ? r.history() : json(200, []);
    if (url.startsWith(`${B}/conversations/`)) return r.detail!(url);
    if (url === `${B}/chat`) return r.chat!(init!);
    if (url.startsWith(`${B}/repos/r1/file`)) return (r.file ?? (() => json(200, fileOut())))();
    if (url.startsWith(`${B}/repos/r1/blame`)) {
      const fn = blames.length > 1 ? blames.shift()! : blames[0];
      return fn();
    }
    throw new Error(`unmocked ${url}`);
  });
  vi.stubGlobal("fetch", f);
  return f;
}
const ok = (body: unknown) => ({ ok: true, status: 200, json: async () => body });
const bad = (status: number, detail: string) => ({ ok: false, status, json: async () => ({ detail }) });
const sse = (chunks: string[]) => ({
  ok: true,
  status: 200,
  body: new ReadableStream<Uint8Array>({
    start(c) {
      for (const ch of chunks) c.enqueue(enc.encode(ch));
      c.close();
    },
  }),
});

const answerFrames = [
  frame("meta", { conversation_id: "c1", trace_id: "t1" }),
  frame("delta", { text: "It verifies the HMAC " }),
  frame("delta", { text: "[api/github.py@abcdef1:5-7]." }),
  frame("citations", { citations: [cit] }),
  frame("done", { message_id: "m1" }),
];

async function ask(q = "how?") {
  render(<ChatPage params={{ orgId: "o1" }} />);
  fireEvent.change(screen.getByLabelText("Your question"), { target: { value: q } });
  fireEvent.click(screen.getByRole("button", { name: "Send" }));
}

beforeEach(() => {
  Element.prototype.scrollIntoView = vi.fn();
});
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("chat page", () => {
  test("empty state, then streams answer with citation chip", async () => {
    setup({ chat: () => sse(answerFrames) });
    render(<ChatPage params={{ orgId: "o1" }} />);
    expect(screen.getByText(/No messages yet/)).toBeTruthy();
    expect(screen.getAllByRole("button", { name: /webhook signature/ }).length).toBe(1);
    cleanup();
    await ask("how does it work?");
    expect(screen.getByTestId("user-message").textContent).toBe("how does it work?");
    await waitFor(() => expect(screen.getByRole("button", { name: /Open acme\/api\/api\/github.py@abcdef1:5-7/ })).toBeTruthy());
    expect(screen.getByTestId("answer").textContent).toContain("It verifies the HMAC");
    expect(screen.getByRole("button", { name: "Send" })).toBeTruthy();
  });

  test("sends repo scope and reuses conversation id", async () => {
    const f = setup({ chat: () => sse(answerFrames) });
    await ask("one");
    await waitFor(() => screen.getByRole("button", { name: "Send" }));
    await waitFor(() => expect(screen.getByRole("tab", { name: "api" })).toBeTruthy());
    fireEvent.change(screen.getByLabelText("Your question"), { target: { value: "two" } });
    fireEvent.click(screen.getByRole("button", { name: "Send" }));
    await waitFor(() => expect(f.mock.calls.filter((c) => c[0] === `${B}/chat`).length).toBe(2));
    const second = JSON.parse(f.mock.calls.filter((c) => c[0] === `${B}/chat`)[1][1]!.body);
    expect(second).toMatchObject({ conversation_id: "c1", message: "two" });
  });

  test("input disabled while streaming, Stop aborts", async () => {
    setup({
      chat: (init) => ({
        ok: true,
        status: 200,
        body: new ReadableStream<Uint8Array>({
          start(c) {
            c.enqueue(enc.encode(frame("meta", { conversation_id: "c1", trace_id: "t" }) + frame("delta", { text: "partial" })));
            init.signal.addEventListener("abort", () => c.error(new DOMException("x", "AbortError")));
          },
        }),
      }),
    });
    await ask();
    await waitFor(() => expect(screen.getByTestId("answer").textContent).toContain("partial"));
    expect((screen.getByLabelText("Your question") as HTMLTextAreaElement).disabled).toBe(true);
    fireEvent.click(screen.getByRole("button", { name: "Stop" }));
    await waitFor(() => expect(screen.getByRole("button", { name: "Send" })).toBeTruthy());
    expect(screen.getByTestId("answer").textContent).toContain("partial");
    expect((screen.getByLabelText("Your question") as HTMLTextAreaElement).disabled).toBe(false);
    expect(screen.queryByRole("alert")).toBeNull();
  });

  test("stream error event and HTTP error render in danger", async () => {
    setup({ chat: () => sse([frame("meta", { conversation_id: "c1", trace_id: "t" }), frame("error", { message: "LLM failed" })]) });
    await ask();
    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toBe("LLM failed");
    expect(alert.className).toContain("text-danger");
    cleanup();
    setup({ chat: () => bad(409, "Embedding model mismatch") });
    await ask();
    expect((await screen.findByRole("alert")).textContent).toBe("Embedding model mismatch");
  });

  test("inline marker click opens viewer at cited range", async () => {
    setup({ chat: () => sse(answerFrames), blame: [() => ok(blameOut)] });
    await ask();
    const inline = await screen.findByRole("button", { name: "[api/github.py@abcdef1:5-7]" });
    fireEvent.click(inline);
    const dlg = await screen.findByRole("dialog");
    expect(dlg).toBeTruthy();
    await waitFor(() => expect(screen.getByTestId("code-view")).toBeTruthy());
    const hl = document.querySelectorAll('[data-highlight="true"]');
    expect(Array.from(hl).map((n) => n.getAttribute("data-line"))).toEqual(["5", "6", "7"]);
  });
});

const conv1 = { id: "c9", repository_id: "r1", title: "How does auth work?", created_at: "2026-01-01T00:00:00Z", updated_at: "2026-01-01T00:00:00Z" };

describe("chat UX", () => {
  test("suggested question fills and sends, scoped to chosen repo", async () => {
    const f = setup({ chat: () => sse(answerFrames) });
    render(<ChatPage params={{ orgId: "o1" }} />);
    fireEvent.click(await screen.findByRole("tab", { name: "api" }));
    fireEvent.click(screen.getByRole("button", { name: "How is a repo indexed?" }));
    await waitFor(() => expect(screen.getByTestId("user-message").textContent).toBe("How is a repo indexed?"));
    const body = JSON.parse(f.mock.calls.find((c) => c[0] === `${B}/chat`)![1]!.body);
    expect(body).toMatchObject({ message: "How is a repo indexed?", repo_id: "r1" });
  });

  test("?repo= preselects the scope", async () => {
    window.history.pushState({}, "", "/orgs/o1/chat?repo=r1");
    setup({ chat: () => sse(answerFrames) });
    render(<ChatPage params={{ orgId: "o1" }} />);
    await waitFor(() => expect(screen.getByRole("tab", { name: "api" }).getAttribute("aria-selected")).toBe("true"));
    window.history.pushState({}, "", "/");
  });

  test("composer: Enter sends, Shift+Enter does not; hint and Send state", async () => {
    const f = setup({ chat: () => sse(answerFrames) });
    render(<ChatPage params={{ orgId: "o1" }} />);
    expect(screen.getByText(/Enter to send/)).toBeTruthy();
    expect((screen.getByRole("button", { name: "Send" }) as HTMLButtonElement).disabled).toBe(true);
    const ta = screen.getByLabelText("Your question");
    fireEvent.change(ta, { target: { value: "hello" } });
    fireEvent.keyDown(ta, { key: "Enter", shiftKey: true });
    expect(f.mock.calls.some((c) => c[0] === `${B}/chat`)).toBe(false);
    fireEvent.keyDown(ta, { key: "Enter" });
    await waitFor(() => expect(f.mock.calls.some((c) => c[0] === `${B}/chat`)).toBe(true));
    await waitFor(() => expect(document.activeElement).toBe(ta));
  });

  test("character counter appears near the limit", () => {
    setup({ chat: () => sse(answerFrames) });
    render(<ChatPage params={{ orgId: "o1" }} />);
    const ta = screen.getByLabelText("Your question");
    expect(screen.queryByTestId("char-count")).toBeNull();
    fireEvent.change(ta, { target: { value: "x".repeat(3600) } });
    expect(screen.getByTestId("char-count").textContent).toBe("3,600 / 4,000");
  });

  test("labels, Sources heading, copy answer", async () => {
    const writeText = vi.fn(async () => {});
    Object.defineProperty(navigator, "clipboard", { value: { writeText }, configurable: true });
    setup({ chat: () => sse(answerFrames) });
    await ask();
    await screen.findByRole("heading", { name: "Sources" });
    expect(screen.getByLabelText("You")).toBeTruthy();
    expect(screen.getByLabelText("Warden")).toBeTruthy();
    fireEvent.click(await screen.findByRole("button", { name: "Copy answer" }));
    await waitFor(() => expect(screen.getByRole("button", { name: "Copied" })).toBeTruthy());
    expect(writeText).toHaveBeenCalledWith("It verifies the HMAC [api/github.py@abcdef1:5-7].");
  });

  test("weak answer is muted with a rephrase hint and no copy button", async () => {
    setup({ chat: () => sse([frame("meta", { conversation_id: "c1", trace_id: "t" }), frame("delta", { text: "I couldn't find this in the indexed code." }), frame("done", { message_id: "m" })]) });
    await ask();
    expect((await screen.findByTestId("weak-hint")).textContent).toMatch(/rephras/);
    expect(screen.getByTestId("answer").className).toContain("bg-hatched");
    expect(screen.queryByRole("button", { name: "Copy answer" })).toBeNull();
  });

  test("typing indicator while waiting for the first token", async () => {
    setup({ chat: (init) => ({ ok: true, status: 200, body: new ReadableStream<Uint8Array>({ start(c) { init.signal.addEventListener("abort", () => c.error(new DOMException("x", "AbortError"))); } }) }) });
    await ask();
    expect(await screen.findByRole("status", { name: "Warden is thinking" })).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Stop" }));
    await waitFor(() => expect(screen.queryByRole("status", { name: "Warden is thinking" })).toBeNull());
  });

  test("New chat clears messages and starts a fresh conversation", async () => {
    const f = setup({ chat: () => sse(answerFrames) });
    await ask("one");
    await screen.findByRole("button", { name: "Copy answer" });
    fireEvent.click(screen.getByRole("button", { name: "New chat" }));
    expect(screen.queryByTestId("user-message")).toBeNull();
    fireEvent.change(screen.getByLabelText("Your question"), { target: { value: "two" } });
    fireEvent.click(screen.getByRole("button", { name: "Send" }));
    await waitFor(() => expect(f.mock.calls.filter((c) => c[0] === `${B}/chat`).length).toBe(2));
    expect(JSON.parse(f.mock.calls.filter((c) => c[0] === `${B}/chat`)[1][1]!.body).conversation_id).toBeUndefined();
  });

  test("history lists conversations; opening one restores messages and citations", async () => {
    const f = setup({
      chat: () => sse(answerFrames),
      history: () => ok([conv1]),
      detail: () => ok({ ...conv1, messages: [
        { id: "m1", role: "user", content: "How does auth work?", citations: [], trace_id: null, created_at: "x" },
        { id: "m2", role: "assistant", content: "Via sessions.", citations: [cit], trace_id: "t", created_at: "x" },
      ] }),
    });
    render(<ChatPage params={{ orgId: "o1" }} />);
    fireEvent.click(await screen.findByTestId("history-item"));
    await waitFor(() => expect(screen.getByTestId("answer").textContent).toContain("Via sessions."));
    expect(screen.getByTestId("user-message").textContent).toBe("How does auth work?");
    expect(screen.getByRole("button", { name: /Open acme\/api/ })).toBeTruthy();
    expect(f).toHaveBeenCalledWith(`${B}/conversations/c9`, expect.anything());
    // follow-up continues that conversation
    fireEvent.change(screen.getByLabelText("Your question"), { target: { value: "more" } });
    fireEvent.click(screen.getByRole("button", { name: "Send" }));
    await waitFor(() => expect(f.mock.calls.some((c) => c[0] === `${B}/chat`)).toBe(true));
    expect(JSON.parse(f.mock.calls.find((c) => c[0] === `${B}/chat`)![1]!.body).conversation_id).toBe("c9");
  });

  test("history failure degrades gracefully; open failure shows an alert", async () => {
    setup({ chat: () => sse(answerFrames), history: () => ({ ok: false, status: 500, json: async () => ({}) }) });
    render(<ChatPage params={{ orgId: "o1" }} />);
    expect(await screen.findByText("History is unavailable right now.")).toBeTruthy();
    expect(screen.getByLabelText("Your question")).toBeTruthy();
    cleanup();
    setup({ chat: () => sse(answerFrames), history: () => ok([conv1]), detail: () => bad(404, "nope") });
    render(<ChatPage params={{ orgId: "o1" }} />);
    fireEvent.click(await screen.findByTestId("history-item"));
    expect((await screen.findByRole("alert")).textContent).toBe("Could not open that conversation.");
  });

  test("history sheet opens on phones via the History button", async () => {
    setup({ chat: () => sse(answerFrames), history: () => ok([conv1]) });
    render(<ChatPage params={{ orgId: "o1" }} />);
    fireEvent.click(screen.getByRole("button", { name: "History" }));
    const dlg = await screen.findByRole("dialog");
    expect(dlg.textContent).toContain("How does auth work?");
  });
});

describe("code viewer", () => {
  async function open(routes: Partial<Routes> = {}) {
    const f = setup({ chat: () => sse(answerFrames), blame: [() => ok(blameOut)], ...routes });
    await ask();
    fireEvent.click(await screen.findByRole("button", { name: /^Open acme/ }));
    await screen.findByRole("dialog");
    return f;
  }
  const count = (f: ReturnType<typeof setup>, part: string) => f.mock.calls.filter((c) => String(c[0]).includes(part)).length;

  test("tab switching Code / Raw / Blame", async () => {
    await open();
    await screen.findByTestId("code-view");
    fireEvent.click(screen.getByRole("tab", { name: "Raw" }));
    expect(screen.getByTestId("raw-view").textContent).toBe("l5\nl6\nl7");
    fireEvent.click(screen.getByLabelText("Cited lines"));
    expect(screen.getByTestId("raw-view").textContent).toBe(fileOut().content);
    fireEvent.click(screen.getByRole("tab", { name: "Blame" }));
    await screen.findByTestId("blame-view");
    expect(screen.getAllByTestId("blame-range")).toHaveLength(2);
    expect(screen.getByText("ann")).toBeTruthy();
    expect(screen.getByText("Bob")).toBeTruthy();
    fireEvent.click(screen.getByRole("tab", { name: "Code" }));
    expect(screen.getByTestId("code-view")).toBeTruthy();
  });

  test("Raw copy shows Copied", async () => {
    const writeText = vi.fn(async () => {});
    Object.defineProperty(navigator, "clipboard", { value: { writeText }, configurable: true });
    await open();
    await screen.findByTestId("code-view");
    fireEvent.click(screen.getByRole("tab", { name: "Raw" }));
    fireEvent.click(screen.getByRole("button", { name: "Copy" }));
    await waitFor(() => expect(screen.getByRole("button", { name: "Copied" })).toBeTruthy());
    expect(writeText).toHaveBeenCalledWith("l5\nl6\nl7");
  });

  test("blame loads lazily and only once", async () => {
    const f = await open();
    await screen.findByTestId("code-view");
    expect(count(f, "/blame")).toBe(0);
    fireEvent.click(screen.getByRole("tab", { name: "Blame" }));
    await screen.findByTestId("blame-view");
    fireEvent.click(screen.getByRole("tab", { name: "Code" }));
    fireEvent.click(screen.getByRole("tab", { name: "Blame" }));
    expect(count(f, "/blame")).toBe(1);
  });

  test("blame failure shows error and retry succeeds", async () => {
    const f = await open({ blame: [() => bad(502, "GitHub unavailable"), () => ok(blameOut)] });
    await screen.findByTestId("code-view");
    fireEvent.click(screen.getByRole("tab", { name: "Blame" }));
    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toBe("GitHub unavailable");
    fireEvent.click(screen.getByRole("button", { name: "Retry" }));
    await screen.findByTestId("blame-view");
    expect(count(f, "/blame")).toBe(2);
  });

  test("stale note shown", async () => {
    await open({ file: () => ok(fileOut({ stale: true })) });
    await screen.findByTestId("code-view");
    expect(screen.getByRole("status").textContent).toContain("changed since this answer");
  });

  test("non-viewable path shows graceful message", async () => {
    await open({ file: () => bad(404, "nope") });
    expect((await screen.findByRole("alert")).textContent).toBe("This file is not viewable here.");
  });

  test("Escape closes the dialog", async () => {
    await open();
    fireEvent.keyDown(document, { key: "Escape" });
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  });
});
