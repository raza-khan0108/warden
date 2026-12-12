import { API } from "./api";

export type Citation = {
  path: string;
  sha: string;
  start_line: number;
  end_line: number;
  repository_id: string;
  repo: string;
  chunk_id: string;
};

export type ChatMessage = {
  id: string;
  role: "user" | "assistant";
  content: string;
  citations: Citation[];
  trace_id: string | null;
  created_at: string;
};

export type ChatEvent =
  | { type: "meta"; conversation_id: string; trace_id: string }
  | { type: "delta"; text: string }
  | { type: "citations"; citations: Citation[] }
  | { type: "done"; message_id: string }
  | { type: "error"; message: string };

export class ChatHttpError extends Error {
  constructor(
    public status: number,
    message: string,
  ) {
    super(message);
    this.name = "ChatHttpError";
  }
}

/** Incremental SSE parser: feed chunks, get complete frames. Handles CRLF/CR and split frames. */
export class SseParser {
  private buf = "";
  push(chunk: string): { event: string; data: string }[] {
    this.buf += chunk;
    const out: { event: string; data: string }[] = [];
    // Normalise newlines, keeping a trailing lone CR (may be half of a CRLF).
    let text = this.buf.replace(/\r\n/g, "\n");
    let tail = "";
    if (text.endsWith("\r")) {
      tail = "\r";
      text = text.slice(0, -1);
    }
    text = text.replace(/\r/g, "\n");
    let idx: number;
    while ((idx = text.indexOf("\n\n")) !== -1) {
      const frame = parseFrame(text.slice(0, idx));
      text = text.slice(idx + 2);
      if (frame) out.push(frame);
    }
    this.buf = text + tail;
    return out;
  }
}

function parseFrame(raw: string): { event: string; data: string } | null {
  let event = "message";
  const data: string[] = [];
  for (const line of raw.split("\n")) {
    if (!line || line.startsWith(":")) continue;
    const c = line.indexOf(":");
    const field = c === -1 ? line : line.slice(0, c);
    let value = c === -1 ? "" : line.slice(c + 1);
    if (value.startsWith(" ")) value = value.slice(1);
    if (field === "event") event = value;
    else if (field === "data") data.push(value);
  }
  if (data.length === 0) return null;
  return { event, data: data.join("\n") };
}

function toEvent(f: { event: string; data: string }): ChatEvent | null {
  let d: Record<string, unknown>;
  try {
    d = JSON.parse(f.data);
  } catch {
    return null;
  }
  switch (f.event) {
    case "meta":
      return { type: "meta", conversation_id: String(d.conversation_id), trace_id: String(d.trace_id) };
    case "delta":
      return { type: "delta", text: String(d.text ?? "") };
    case "citations":
      return { type: "citations", citations: (d.citations as Citation[]) ?? [] };
    case "done":
      return { type: "done", message_id: String(d.message_id) };
    case "error":
      return { type: "error", message: String(d.message ?? "Something went wrong.") };
    default:
      return null;
  }
}

/** Parse a fetch body into typed chat events. */
export async function* parseChatStream(body: ReadableStream<Uint8Array>): AsyncGenerator<ChatEvent> {
  const reader = body.getReader();
  const decoder = new TextDecoder();
  const parser = new SseParser();
  try {
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      for (const f of parser.push(decoder.decode(value, { stream: true }))) {
        const ev = toEvent(f);
        if (ev) yield ev;
      }
    }
    for (const f of parser.push(decoder.decode() + "\n\n")) {
      const ev = toEvent(f);
      if (ev) yield ev;
    }
  } finally {
    reader.releaseLock();
  }
}

async function errorMessage(res: Response): Promise<string> {
  try {
    const j = await res.json();
    if (typeof j?.detail === "string") return j.detail;
    if (Array.isArray(j?.detail)) return "Message must be 1 to 4000 characters.";
  } catch {
    /* ignore */
  }
  return `Request failed (${res.status})`;
}

export type ChatRequest = { conversation_id?: string; repo_id?: string; message: string };

/** POST the chat request and yield events. Throws ChatHttpError for pre-stream failures; abort via signal. */
export async function* streamChat(
  orgId: string,
  req: ChatRequest,
  signal?: AbortSignal,
): AsyncGenerator<ChatEvent> {
  const res = await fetch(`${API}/orgs/${orgId}/chat`, {
    method: "POST",
    credentials: "include",
    headers: { "Content-Type": "application/json", Accept: "text/event-stream" },
    body: JSON.stringify(req),
    signal,
  });
  if (!res.ok) throw new ChatHttpError(res.status, await errorMessage(res));
  if (!res.body) throw new ChatHttpError(res.status, "Empty response from server.");
  yield* parseChatStream(res.body);
}

/** Format a citation as `file@sha7:start-end` (path truncated from the left if long). */
export function citationLabel(c: Pick<Citation, "path" | "sha" | "start_line" | "end_line">, max = 40): string {
  let path = c.path;
  if (path.length > max) path = "…" + path.slice(path.length - (max - 1));
  return `${path}@${c.sha.slice(0, 7)}:${c.start_line}-${c.end_line}`;
}

export type TextPart = { text: string; citation?: Citation };

/** Split answer text on inline [path@sha7:start-end] markers; markers matching a citation become links. */
export function splitCitations(text: string, citations: Citation[]): TextPart[] {
  const re = /\[([^\[\]\s@]+)@([0-9a-fA-F]{7,40}):(\d+)-(\d+)\]/g;
  const parts: TextPart[] = [];
  let last = 0;
  let m: RegExpExecArray | null;
  while ((m = re.exec(text))) {
    const [raw, path, sha, s, e] = m;
    const cit = citations.find(
      (c) =>
        c.path === path &&
        c.sha.toLowerCase().startsWith(sha.toLowerCase().slice(0, 7)) &&
        c.start_line === Number(s) &&
        c.end_line === Number(e),
    );
    if (!cit) continue;
    if (m.index > last) parts.push({ text: text.slice(last, m.index) });
    parts.push({ text: raw, citation: cit });
    last = m.index + raw.length;
  }
  if (last < text.length) parts.push({ text: text.slice(last) });
  return parts;
}

/** Fixed answer the backend returns when retrieval is too weak to answer. */
export const WEAK_ANSWER = "I couldn't find this in the indexed code.";
export function isWeakAnswer(text: string): boolean {
  return text.trim() === WEAK_ANSWER;
}

export type ConversationOut = {
  id: string;
  repository_id: string | null;
  title: string | null;
  created_at: string;
  updated_at: string;
};
export type ConversationDetail = ConversationOut & { messages: ChatMessage[] };

export async function fetchConversations(orgId: string, signal?: AbortSignal): Promise<ConversationOut[]> {
  const res = await fetch(`${API}/orgs/${orgId}/conversations`, { credentials: "include", signal });
  if (!res.ok) throw new ChatHttpError(res.status, `Request failed (${res.status})`);
  return res.json();
}

export async function fetchConversation(
  orgId: string,
  id: string,
  signal?: AbortSignal,
): Promise<ConversationDetail> {
  const res = await fetch(`${API}/orgs/${orgId}/conversations/${id}`, { credentials: "include", signal });
  if (!res.ok) throw new ChatHttpError(res.status, `Request failed (${res.status})`);
  return res.json();
}
