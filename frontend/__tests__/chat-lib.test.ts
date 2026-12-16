import { describe, expect, test, vi, afterEach } from "vitest";
import { ChatHttpError, SseParser, citationLabel, parseChatStream, splitCitations, streamChat, type ChatEvent } from "../lib/chat";

const enc = new TextEncoder();
function stream(chunks: string[]) {
  return new ReadableStream<Uint8Array>({
    start(c) {
      for (const ch of chunks) c.enqueue(enc.encode(ch));
      c.close();
    },
  });
}
async function collect(g: AsyncGenerator<ChatEvent>) {
  const out: ChatEvent[] = [];
  for await (const e of g) out.push(e);
  return out;
}
const frame = (e: string, d: unknown) => `event: ${e}\ndata: ${JSON.stringify(d)}\n\n`;

afterEach(() => vi.unstubAllGlobals());

describe("SSE parser", () => {
  test("parses full sequence", async () => {
    const body = stream([
      frame("meta", { conversation_id: "c1", trace_id: "t1" }) +
        frame("delta", { text: "Hi" }) +
        frame("citations", { citations: [] }) +
        frame("done", { message_id: "m1" }),
    ]);
    const evs = await collect(parseChatStream(body));
    expect(evs.map((e) => e.type)).toEqual(["meta", "delta", "citations", "done"]);
  });

  test("frames split across arbitrary chunks, including multi-byte chars", async () => {
    const all = frame("delta", { text: "héllo" }) + frame("delta", { text: "wörld" });
    const bytes = enc.encode(all);
    const chunks = new ReadableStream<Uint8Array>({
      start(c) {
        for (let i = 0; i < bytes.length; i += 3) c.enqueue(bytes.slice(i, i + 3));
        c.close();
      },
    });
    const evs = await collect(parseChatStream(chunks));
    expect(evs).toEqual([
      { type: "delta", text: "héllo" },
      { type: "delta", text: "wörld" },
    ]);
  });

  test("CRLF line endings, even when CR and LF are split", () => {
    const p = new SseParser();
    const a = p.push('event: delta\r\ndata: {"text":"a"}\r');
    const b = p.push("\n\r\n");
    expect(a).toEqual([]);
    expect(b).toEqual([{ event: "delta", data: '{"text":"a"}' }]);
  });

  test("error event is surfaced", async () => {
    const evs = await collect(parseChatStream(stream([frame("error", { message: "boom" })])));
    expect(evs).toEqual([{ type: "error", message: "boom" }]);
  });

  test("ignores comments and malformed json", async () => {
    const evs = await collect(
      parseChatStream(stream([": ping\n\n", "event: delta\ndata: {nope\n\n", frame("delta", { text: "ok" })])),
    );
    expect(evs).toEqual([{ type: "delta", text: "ok" }]);
  });
});

describe("streamChat", () => {
  test("throws ChatHttpError with detail for pre-stream errors", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => ({ ok: false, status: 409, json: async () => ({ detail: "Re-index first" }) })));
    await expect(collect(streamChat("o1", { message: "x" }))).rejects.toMatchObject({
      status: 409,
      message: "Re-index first",
    });
    expect(ChatHttpError).toBeDefined();
  });

  test("abort stops the stream", async () => {
    const ac = new AbortController();
    vi.stubGlobal(
      "fetch",
      vi.fn(async (_u: string, init: { signal: AbortSignal }) => {
        const body = new ReadableStream<Uint8Array>({
          start(c) {
            c.enqueue(enc.encode(frame("delta", { text: "a" })));
            init.signal.addEventListener("abort", () => c.error(new DOMException("aborted", "AbortError")));
          },
        });
        return { ok: true, status: 200, body };
      }),
    );
    const g = streamChat("o1", { message: "x" }, ac.signal);
    const first = await g.next();
    expect(first.value).toEqual({ type: "delta", text: "a" });
    ac.abort();
    await expect(g.next()).rejects.toMatchObject({ name: "AbortError" });
  });
});

describe("citation helpers", () => {
  const c = {
    path: "backend/app/api/github.py",
    sha: "abcdef1234567890",
    start_line: 10,
    end_line: 20,
    repository_id: "r1",
    repo: "acme/api",
    chunk_id: "k1",
  };
  test("label truncates long paths and uses sha7", () => {
    expect(citationLabel(c)).toBe("backend/app/api/github.py@abcdef1:10-20");
    const long = citationLabel({ ...c, path: "a/".repeat(40) + "f.py" });
    expect(long.startsWith("…")).toBe(true);
    expect(long.endsWith("f.py@abcdef1:10-20")).toBe(true);
  });
  test("splitCitations tolerates a wrong or missing sha, a narrowed range and a source-number prefix", () => {
    for (const marker of [
      "[backend/app/api/github.py@0123456:10-20]",
      "[backend/app/api/github.py@10-20]",
      "[backend/app/api/github.py@abcdef1:12-15]",
      "【5†backend/app/api/github.py@abcdef1:10-20】",
    ]) {
      const parts = splitCitations(`See ${marker}.`, [c]);
      expect(parts.filter((p) => p.citation)).toHaveLength(1);
      expect(parts.find((p) => p.citation)!.text).toBe("[backend/app/api/github.py@abcdef1:10-20]");
    }
  });
  test("splitCitations links each resolvable part of a list and never guesses", () => {
    const d = { ...c, path: "b.py", chunk_id: "k2", start_line: 30, end_line: 40 };
    const parts = splitCitations(
      "See [backend/app/api/github.py@abcdef1:10-12, b.py@abcdef1:31-33, nope.py@abcdef1:1-2].",
      [c, d],
    );
    expect(parts.filter((p) => p.citation).map((p) => p.citation!.chunk_id)).toEqual(["k1", "k2"]);
    // ambiguous: 12-14 sits inside both same-path chunks, so no link
    const e = { ...c, chunk_id: "k3", start_line: 12, end_line: 30 };
    expect(
      splitCitations("[backend/app/api/github.py@13-14]", [c, e]).filter((p) => p.citation),
    ).toHaveLength(0);
    // start="1" end="5" attributes are not citations
    expect(
      splitCitations('[backend/app/api/github.py@abcdef1 start="10" end="20"]', [c]).filter((p) => p.citation),
    ).toHaveLength(0);
  });
  test("splitCitations links only matching markers", () => {
    const parts = splitCitations(
      "See [backend/app/api/github.py@abcdef1:10-20] and [other.py@abcdef1:1-2].",
      [c],
    );
    expect(parts.filter((p) => p.citation)).toHaveLength(1);
    expect(parts.map((p) => p.text).join("")).toBe(
      "See [backend/app/api/github.py@abcdef1:10-20] and [other.py@abcdef1:1-2].",
    );
  });
});
