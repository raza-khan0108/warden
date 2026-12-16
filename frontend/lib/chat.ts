import { API, apiFetch } from "./api";

export type Citation = {
  path: string;
  sha: string;
  start_line: number;
  end_line: number;
  repository_id: string;
  repo: string;
  chunk_id: string;
  source_type?: "code" | "doc" | "issue" | "pr";
  url?: string | null;
};

export type SourceType = "code" | "doc" | "issue" | "pr";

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
  | { type: "error"; message: string; code?: string; retryable?: boolean };

export class ChatHttpError extends Error {
  constructor(
    public status: number,
    message: string,
    public code?: string,
    public resetAt?: string,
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
      return {
        type: "error",
        message: String(d.message ?? "Something went wrong."),
        code: typeof d.code === "string" ? d.code : undefined,
        retryable: typeof d.retryable === "boolean" ? d.retryable : undefined,
      };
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

async function httpError(res: Response): Promise<ChatHttpError> {
  let message = `Request failed (${res.status})`;
  let code: string | undefined;
  let resetAt: string | undefined;
  try {
    const j = await res.json();
    if (typeof j?.detail === "string") message = j.detail;
    else if (Array.isArray(j?.detail)) message = "Message must be 1 to 4000 characters.";
    if (typeof j?.code === "string") code = j.code;
    if (typeof j?.reset_at === "string") resetAt = j.reset_at;
  } catch {
    /* ignore */
  }
  return new ChatHttpError(res.status, message, code, resetAt);
}

export type ChatRequest = {
  conversation_id?: string;
  repo_id?: string;
  message: string;
  source_types?: SourceType[];
};

/** POST the chat request and yield events. Throws ChatHttpError for pre-stream failures; abort via signal. */
export async function* streamChat(
  orgId: string,
  req: ChatRequest,
  signal?: AbortSignal,
): AsyncGenerator<ChatEvent> {
  const res = await apiFetch(`${API}/orgs/${orgId}/chat`, {
    method: "POST",
    credentials: "include",
    headers: { "Content-Type": "application/json", Accept: "text/event-stream" },
    body: JSON.stringify(req),
    signal,
  });
  if (!res.ok) throw await httpError(res);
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

type CiteTarget = { path: string; sha: string | null; start: number; end: number };

/** The parts of one bracketed marker: "[a.py@abc1234:1-5]", "[a.py@1-5]", "[a.py@abc1234:1-5, 9-12]". */
function markerParts(inner: string): CiteTarget[] {
  const out: CiteTarget[] = [];
  let path: string | null = null;
  for (const raw of inner.split(",")) {
    const piece = raw.trim();
    let rest: string;
    const at = piece.lastIndexOf("@");
    if (at >= 0) {
      path = piece.slice(0, at).trim().replace(/^\d+[†‡*]/, "");
      rest = piece.slice(at + 1).trim();
    } else if (path && /^\d+(?:-\d+)?$/.test(piece)) {
      rest = piece; // same file again
    } else continue;
    const m = /^(?:([0-9a-fA-F]{7,40}):)?(\d+)(?:-(\d+))?$/.exec(rest);
    if (!m || !path) continue;
    out.push({ path, sha: m[1] ?? null, start: Number(m[2]), end: Number(m[3] ?? m[2]) });
  }
  return out;
}

/** Mirror of the backend resolver: the one cited chunk a marker names (same path, line range equal to
 *  or inside the chunk's; a wrong or missing sha is tolerated), else null. Never guesses. */
function resolveCitation(t: CiteTarget, citations: Citation[]): Citation | null {
  if (t.start > t.end) return null;
  let cands = citations.filter((c) => c.path === t.path);
  if (t.sha) {
    const narrow = cands.filter((c) => c.sha.toLowerCase().startsWith(t.sha!.toLowerCase().slice(0, 7)));
    if (narrow.length) cands = narrow;
  }
  const exact = cands.filter((c) => c.start_line === t.start && c.end_line === t.end);
  if (exact.length) return exact.length === 1 ? exact[0] : null;
  const inside = cands.filter((c) => c.start_line <= t.start && t.end <= c.end_line);
  return inside.length === 1 ? inside[0] : null;
}

/** Split answer text on inline citation markers; markers that resolve to a citation become links.
 *  A bracket holding several parts yields one link per part that resolves. */
export function splitCitations(text: string, citations: Citation[]): TextPart[] {
  const re = /[\[【]([^\[\]【】\n]*@[^\[\]【】\n]*)[\]】]/g;
  const parts: TextPart[] = [];
  let last = 0;
  let m: RegExpExecArray | null;
  while ((m = re.exec(text))) {
    const resolved = markerParts(m[1]).map((t) => resolveCitation(t, citations));
    if (!resolved.some((c) => c)) continue;
    if (m.index > last) parts.push({ text: text.slice(last, m.index) });
    resolved.forEach((cit, i) => {
      if (i > 0) parts.push({ text: " " });
      if (cit) parts.push({ text: `[${cit.path}@${cit.sha.slice(0, 7)}:${cit.start_line}-${cit.end_line}]`, citation: cit });
    });
    last = m.index + m[0].length;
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
  const res = await apiFetch(`${API}/orgs/${orgId}/conversations`, { credentials: "include", signal });
  if (!res.ok) throw new ChatHttpError(res.status, `Request failed (${res.status})`);
  return res.json();
}

export async function fetchConversation(
  orgId: string,
  id: string,
  signal?: AbortSignal,
): Promise<ConversationDetail> {
  const res = await apiFetch(`${API}/orgs/${orgId}/conversations/${id}`, { credentials: "include", signal });
  if (!res.ok) throw new ChatHttpError(res.status, `Request failed (${res.status})`);
  return res.json();
}

// ---- Source scope ----

/** Default (code + docs) sends nothing so the backend default applies; otherwise all four types. */
export function sourceTypesFor(includeIssuesPrs: boolean): SourceType[] | undefined {
  return includeIssuesPrs ? ["code", "doc", "issue", "pr"] : undefined;
}

// ---- Citation routing ----

/** Issue/PR citations link out to GitHub (https only); code/doc open the viewer. */
export function citationTarget(c: Pick<Citation, "source_type" | "url">): { kind: "external"; url: string } | { kind: "viewer" } {
  if ((c.source_type === "issue" || c.source_type === "pr") && typeof c.url === "string" && /^https:\/\//i.test(c.url)) {
    return { kind: "external", url: c.url };
  }
  return { kind: "viewer" };
}

export function citationChipLabel(c: Citation): string {
  if (c.source_type === "issue" || c.source_type === "pr") {
    const n = /\/(?:issues|pull)\/(\d+)/.exec(c.url ?? "")?.[1];
    const kind = c.source_type === "pr" ? "PR" : "Issue";
    return `${c.repo} ${kind}${n ? ` #${n}` : ""}`;
  }
  return citationLabel(c);
}

// ---- Error state mapping ----

export type ChatErrorKind =
  | "budget"
  | "no_provider"
  | "busy"
  | "provider_auth"
  | "embedding_mismatch"
  | "not_found"
  | "signed_out"
  | "network"
  | "generic";

export type ChatErrorView = { kind: ChatErrorKind; title: string; message: string; retryable: boolean };

export function formatResetTime(iso: string | undefined, locale?: string): string | null {
  if (!iso) return null;
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return null;
  return d.toLocaleString(locale, { dateStyle: "medium", timeStyle: "short" });
}

/** Map a pre-stream HTTP error or an SSE error frame to a distinct, user-facing state. */
export function describeChatError(
  e: { status?: number; code?: string; message?: string; resetAt?: string; retryable?: boolean },
  locale?: string,
): ChatErrorView {
  const detail = e.message?.trim() || "";
  if (e.status === 401 || e.status === 403) {
    return { kind: "signed_out", title: "Signed out", message: "Sign in again to keep chatting.", retryable: false };
  }
  switch (e.code) {
    case "token_budget_exceeded": {
      const t = formatResetTime(e.resetAt, locale);
      return {
        kind: "budget",
        title: "Token budget used up",
        message: t ? `Your organization's token budget is used up. It resets ${t}.` : "Your organization's token budget is used up. Try again after it resets.",
        retryable: false,
      };
    }
    case "no_provider":
      return {
        kind: "no_provider",
        title: "No model provider configured",
        message: "Configure a model provider for this organization to start chatting.",
        retryable: false,
      };
    case "providers_unavailable":
    case "rate_limited":
      return {
        kind: "busy",
        title: e.code === "rate_limited" ? "Rate limited" : "Providers are busy",
        message: "The model providers are busy right now. Try again in a moment.",
        retryable: true,
      };
    case "provider_auth":
      return {
        kind: "provider_auth",
        title: "Provider rejected the credentials",
        message: "The configured model provider rejected its credentials. Check the provider key in settings.",
        retryable: false,
      };
    case "embedding_mismatch":
      return {
        kind: "embedding_mismatch",
        title: "Index needs rebuilding",
        message: detail || "The repository was indexed with a different embedding model. Re-index it, then ask again.",
        retryable: false,
      };
    case "not_found":
      return { kind: "not_found", title: "Not found", message: detail || "That repository or conversation no longer exists.", retryable: false };
  }
  if (e.status === 429) {
    return { kind: "busy", title: "Rate limited", message: "Too many requests. Try again in a moment.", retryable: true };
  }
  if (e.status === 409) {
    return {
      kind: "embedding_mismatch",
      title: "Index needs rebuilding",
      message: detail || "The repository was indexed with a different embedding model. Re-index it, then ask again.",
      retryable: false,
    };
  }
  if (e.status === 404) {
    return { kind: "not_found", title: "Not found", message: detail || "That repository or conversation no longer exists.", retryable: false };
  }
  return {
    kind: "generic",
    title: "Something went wrong",
    message: detail || "Something went wrong. Try again.",
    retryable: e.retryable ?? true,
  };
}
