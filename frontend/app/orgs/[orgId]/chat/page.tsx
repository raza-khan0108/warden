"use client";

import { Fragment, useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import { API, apiFetch } from "../../../../lib/api";
import type { RepoOut } from "../../../../lib/repos";
import {
  ChatHttpError,
  fetchConversation,
  fetchConversations,
  citationTarget,
  describeChatError,
  sourceTypesFor,
  type ChatErrorView,
  isWeakAnswer,
  splitCitations,
  streamChat,
  type ChatMessage,
  type Citation,
  type ConversationOut,
} from "../../../../lib/chat";
import { shortRepoName } from "../../../../lib/time";
import { DarkHeader } from "../../../../components/DarkHeader";
import { Panel } from "../../../../components/Panel";
import { Button, ButtonLink } from "../../../../components/Button";
import { AvatarChip } from "../../../../components/AvatarChip";
import { SegmentedControl } from "../../../../components/SegmentedControl";
import { SelectField } from "../../../../components/SelectField";
import { CitationChip } from "../../../../components/CitationChip";
import { ChatHistory } from "../../../../components/ChatHistory";
import { Dialog } from "../../../../components/Dialog";
import { CodeViewerDialog, type ViewerTarget } from "../../../../components/CodeViewerDialog";

type Turn = {
  id: number;
  role: "user" | "assistant";
  text: string;
  citations: Citation[];
  streaming?: boolean;
  error?: ChatErrorView;
  prompt?: string;
};

const MAX_LEN = 4000;
const COUNTER_FROM = 3500;
const SUGGESTIONS = [
  "How does the webhook signature check work?",
  "How is a repo indexed?",
  "Where is org access enforced?",
  "What does the chat endpoint return?",
];

function AnswerText({
  text,
  citations,
  onOpen,
}: {
  text: string;
  citations: Citation[];
  onOpen: (c: Citation) => void;
}) {
  return (
    <p className="whitespace-pre-wrap break-words">
      {splitCitations(text, citations).map((p, i) =>
        p.citation ? (
          <button
            key={i}
            type="button"
            onClick={() => onOpen(p.citation!)}
            className="break-all font-mono text-xs font-bold text-accent underline hover:text-accent-hover"
          >
            {p.text}
          </button>
        ) : (
          <Fragment key={i}>{p.text}</Fragment>
        ),
      )}
    </p>
  );
}

function CopyButton({ text }: { text: string }) {
  const [copied, setCopied] = useState(false);
  useEffect(() => {
    if (!copied) return;
    const t = setTimeout(() => setCopied(false), 1500);
    return () => clearTimeout(t);
  }, [copied]);
  return (
    <Button
      type="button"
      size="sm"
      variant="tertiary"
      onClick={async () => {
        try {
          await navigator.clipboard.writeText(text);
          setCopied(true);
        } catch {
          /* clipboard unavailable */
        }
      }}
    >
      {copied ? "Copied" : "Copy answer"}
    </Button>
  );
}

function Typing() {
  return (
    <span role="status" aria-label="Warden is thinking" className="inline-flex items-center gap-xs py-xs text-muted">
      <span className="typing-dot" />
      <span className="typing-dot" />
      <span className="typing-dot" />
    </span>
  );
}

function toTurns(messages: ChatMessage[], startId: number): Turn[] {
  return messages.map((m, i) => ({
    id: startId + i,
    role: m.role,
    text: m.content,
    citations: m.citations ?? [],
  }));
}

export default function ChatPage({ params }: { params: { orgId: string } }) {
  const { orgId } = params;
  const [repos, setRepos] = useState<RepoOut[]>([]);
  const [repoId, setRepoId] = useState("");
  const [turns, setTurns] = useState<Turn[]>([]);
  const [input, setInput] = useState("");
  const [busy, setBusy] = useState(false);
  const [signedOut, setSignedOut] = useState(false);
  const [viewer, setViewer] = useState<ViewerTarget | null>(null);
  const [history, setHistory] = useState<ConversationOut[] | null>(null);
  const [historyError, setHistoryError] = useState(false);
  const [openError, setOpenError] = useState<string | null>(null);
  const [activeConv, setActiveConv] = useState<string | undefined>(undefined);
  const [sheet, setSheet] = useState(false);
  const [withIssuesPrs, setWithIssuesPrs] = useState(false);
  const conv = useRef<string | undefined>(undefined);
  const abort = useRef<AbortController | null>(null);
  const nextId = useRef(1);
  const composer = useRef<HTMLTextAreaElement>(null);
  const endRef = useRef<HTMLDivElement>(null);
  const stick = useRef(true);
  const wantedRepo = useRef<string | null>(null);

  const loadHistory = useCallback(() => {
    setHistoryError(false);
    fetchConversations(orgId)
      .then(setHistory)
      .catch(() => setHistoryError(true));
  }, [orgId]);

  useEffect(() => {
    if (typeof window !== "undefined") wantedRepo.current = new URLSearchParams(window.location.search).get("repo");
    let live = true;
    apiFetch(`${API}/orgs/${orgId}/repos`, { credentials: "include" })
      .then(async (r) => {
        if (r.status === 401) {
          if (live) setSignedOut(true);
          return;
        }
        if (r.ok && live) {
          const list: RepoOut[] = await r.json();
          setRepos(list);
          if (wantedRepo.current && list.some((x) => x.id === wantedRepo.current)) setRepoId(wantedRepo.current);
        }
      })
      .catch(() => {});
    loadHistory();
    return () => {
      live = false;
      abort.current?.abort();
    };
  }, [orgId, loadHistory]);

  // Keep the latest message in view while streaming, unless the user scrolled up.
  useEffect(() => {
    const onScroll = () => {
      const d = document.documentElement;
      stick.current = d.scrollHeight - (window.scrollY + window.innerHeight) < 120;
    };
    window.addEventListener("scroll", onScroll, { passive: true });
    return () => window.removeEventListener("scroll", onScroll);
  }, []);
  useEffect(() => {
    if (stick.current && turns.length > 0) endRef.current?.scrollIntoView?.({ block: "end" });
  }, [turns]);

  // Auto-grow composer.
  useLayoutEffect(() => {
    const ta = composer.current;
    if (!ta) return;
    ta.style.height = "auto";
    ta.style.height = `${Math.min(ta.scrollHeight, 200)}px`;
  }, [input]);

  // Return focus to the composer once a reply has finished.
  const wasBusy = useRef(false);
  useEffect(() => {
    if (wasBusy.current && !busy) composer.current?.focus();
    wasBusy.current = busy;
  }, [busy]);

  function patch(id: number, f: (t: Turn) => Turn) {
    setTurns((p) => p.map((t) => (t.id === id ? f(t) : t)));
  }

  function retry(id: number, prompt: string) {
    // Drop the failed exchange (user turn + failed answer) and resend the same message.
    setTurns((p) => p.filter((t) => t.id !== id && t.id !== id - 1));
    void send(prompt, true);
  }

  async function send(override?: string, force = false) {
    const message = (override ?? input).trim();
    if (!message || (busy && !force)) return;
    const uid = nextId.current;
    const aid = uid + 1;
    nextId.current += 2;
    setInput("");
    setBusy(true);
    stick.current = true;
    setTurns((p) => [
      ...p,
      { id: uid, role: "user", text: message, citations: [] },
      { id: aid, role: "assistant", text: "", citations: [], streaming: true },
    ]);
    const ac = new AbortController();
    abort.current = ac;
    try {
      for await (const ev of streamChat(
        orgId,
        { conversation_id: conv.current, repo_id: repoId || undefined, message, source_types: sourceTypesFor(withIssuesPrs) },
        ac.signal,
      )) {
        if (ev.type === "meta") {
          conv.current = ev.conversation_id;
          setActiveConv(ev.conversation_id);
        } else if (ev.type === "delta") patch(aid, (t) => ({ ...t, text: t.text + ev.text }));
        else if (ev.type === "citations") patch(aid, (t) => ({ ...t, citations: ev.citations }));
        else if (ev.type === "error") patch(aid, (t) => ({ ...t, error: describeChatError({ message: ev.message, code: ev.code, retryable: ev.retryable }), prompt: message }));
      }
      patch(aid, (t) => ({ ...t, streaming: false }));
    } catch (e) {
      if ((e as Error).name === "AbortError") {
        patch(aid, (t) => ({ ...t, streaming: false }));
      } else {
        if (e instanceof ChatHttpError && (e.status === 401 || e.status === 403)) setSignedOut(true);
        const view: ChatErrorView =
          e instanceof ChatHttpError
            ? describeChatError({ status: e.status, code: e.code, message: e.message, resetAt: e.resetAt })
            : { kind: "network", title: "Offline", message: "Could not reach the server.", retryable: true };
        patch(aid, (t) => ({ ...t, streaming: false, error: view, prompt: message }));
      }
    } finally {
      setBusy(false);
      abort.current = null;
      loadHistory();
    }
  }

  function newChat() {
    abort.current?.abort();
    conv.current = undefined;
    setActiveConv(undefined);
    setTurns([]);
    setInput("");
    setOpenError(null);
    composer.current?.focus();
  }

  async function openConversation(id: string) {
    setOpenError(null);
    setSheet(false);
    try {
      const d = await fetchConversation(orgId, id);
      abort.current?.abort();
      const start = nextId.current;
      nextId.current += d.messages.length + 1;
      conv.current = d.id;
      setActiveConv(d.id);
      setTurns(toTurns(d.messages, start));
      setRepoId(d.repository_id && repos.some((r) => r.id === d.repository_id) ? d.repository_id : "");
      stick.current = true;
    } catch {
      setOpenError("Could not open that conversation.");
    }
  }

  function openCitation(c: Citation) {
    const target = citationTarget(c);
    if (target.kind === "external") {
      window.open(target.url, "_blank", "noopener,noreferrer");
      return;
    }
    setViewer({
      orgId,
      repoId: c.repository_id,
      repoName: c.repo,
      path: c.path,
      sha: c.sha,
      startLine: c.start_line,
      endLine: c.end_line,
    });
  }

  function changeScope(v: string) {
    setRepoId(v);
    conv.current = undefined;
    setActiveConv(undefined);
  }

  const repoNames = Object.fromEntries(repos.map((r) => [r.id, r.full_name]));
  const scoped = repos.find((r) => r.id === repoId);
  const scopeOptions = [{ value: "", label: "All repos" }, ...repos.map((r) => ({ value: r.id, label: shortRepoName(r.full_name) }))];

  const historyList = (
    <ChatHistory
      conversations={history}
      error={historyError}
      activeId={activeConv}
      repoNames={repoNames}
      openError={openError}
      onOpen={openConversation}
      onRetry={loadHistory}
    />
  );

  return (
    <main className="flex min-h-screen w-full flex-col bg-bg-dark">
      <DarkHeader
        title="Chat"
        subtitle="Ask about the indexed code. Answers cite their sources."
        meta={
          <a href={`/orgs/${orgId}/repos`} className="font-bold text-light underline">
            ← Repositories
          </a>
        }
        action={
          <div className="flex items-center gap-sm">
            <div className="md:hidden">
              <Button type="button" variant="ghost" size="sm" onClick={() => setSheet(true)}>
                History
              </Button>
            </div>
            <Button type="button" variant="ghost" onClick={newChat} disabled={turns.length === 0 && !busy}>
              New chat
            </Button>
          </div>
        }
      />
      <Panel>
        {signedOut && (
          <div className="flex flex-col items-start gap-md">
            <p>Sign in to chat.</p>
            <ButtonLink href={`${API}/auth/github/login`}>Sign in with GitHub</ButtonLink>
          </div>
        )}

        <div className="grid flex-1 grid-cols-1 gap-lg md:grid-cols-[15rem_minmax(0,1fr)]">
          <aside aria-label="History" className="hidden md:block">
            <h2 className="mb-sm text-xl font-bold tracking-tight">History</h2>
            {historyList}
          </aside>

          <div className="flex min-w-0 flex-col gap-md">
            <div className="flex flex-col gap-xs">
              <span id="scope-label" className="text-sm font-bold">
                Search in
              </span>
              {repos.length <= 3 ? (
                <SegmentedControl
                  tone="light"
                  label="Search in"
                  options={scopeOptions}
                  value={repoId}
                  onChange={changeScope}
                  disabled={busy}
                />
              ) : (
                <div className="max-w-sm">
                  <SelectField
                    label="Search in"
                    value={repoId}
                    onChange={(e) => changeScope(e.target.value)}
                    disabled={busy}
                  >
                    <option value="">All repos</option>
                    {repos.map((r) => (
                      <option key={r.id} value={r.id}>
                        {r.full_name}
                      </option>
                    ))}
                  </SelectField>
                </div>
              )}
            </div>

            <div className="flex flex-col gap-xs">
              <span className="text-sm font-bold">Sources</span>
              <SegmentedControl
                tone="light"
                label="Sources"
                options={[
                  { value: "default", label: "Code + docs" },
                  { value: "all", label: "Include issues & PRs" },
                ]}
                value={withIssuesPrs ? "all" : "default"}
                onChange={(v) => setWithIssuesPrs(v === "all")}
                disabled={busy}
              />
            </div>

            <div className="flex flex-1 flex-col">
              {turns.length === 0 ? (
                <div className="flex flex-1 flex-col items-center justify-center gap-md py-xl text-center">
                  <h2 className="text-2xl font-bold tracking-tight">Ask anything about your code</h2>
                  <p className="max-w-md text-sm text-muted">
                    No messages yet. Warden searches {scoped ? scoped.full_name : "your indexed repositories"} and cites the
                    exact lines behind every answer.
                  </p>
                  <ul className="flex max-w-xl flex-wrap justify-center gap-xs">
                    {SUGGESTIONS.map((q) => (
                      <li key={q}>
                        <button
                          type="button"
                          disabled={busy || signedOut}
                          onClick={() => send(q)}
                          className="rounded-pill bg-bg-card px-md py-xs text-sm font-bold text-ink hover:bg-accent hover:text-light focus:outline-none focus-visible:ring-2 focus-visible:ring-accent disabled:opacity-60"
                        >
                          {q}
                        </button>
                      </li>
                    ))}
                  </ul>
                </div>
              ) : (
                <ul aria-live="polite" aria-relevant="additions text" className="flex flex-col gap-lg">
                  {turns.map((t) =>
                    t.role === "user" ? (
                      <li key={t.id} className="flex flex-col items-end gap-xs">
                        <div className="flex items-center gap-xs text-xs font-bold text-muted">
                          You
                          <AvatarChip name="You" tone="blue" />
                        </div>
                        <p
                          data-testid="user-message"
                          className="max-w-[85%] whitespace-pre-wrap break-words rounded-card bg-bg-dark px-lg py-md text-light"
                        >
                          {t.text}
                        </p>
                      </li>
                    ) : (
                      <li key={t.id} className="flex flex-col items-start gap-xs">
                        <div className="flex items-center gap-xs text-xs font-bold text-muted">
                          <AvatarChip name="Warden" tone="green" />
                          Warden
                        </div>
                        <div
                          data-testid="answer"
                          aria-busy={t.streaming ? "true" : undefined}
                          className={
                            "flex w-full max-w-[95%] flex-col gap-sm rounded-card p-lg " +
                            (isWeakAnswer(t.text) ? "bg-hatched text-muted" : "bg-bg-card")
                          }
                        >
                          {t.text ? (
                            <AnswerText text={t.text} citations={t.citations} onOpen={openCitation} />
                          ) : (
                            t.streaming && <Typing />
                          )}
                          {isWeakAnswer(t.text) && (
                            <p data-testid="weak-hint" className="text-sm">
                              Try rephrasing with a function or file name, or pick a specific repository above.
                            </p>
                          )}
                          {t.error && (
                            <div className="flex flex-wrap items-center gap-sm" data-error-kind={t.error.kind}>
                              <p role="alert" className="font-bold text-danger">
                                {t.error.message}
                              </p>
                              {t.error.retryable && t.prompt && (
                                <Button type="button" size="sm" variant="secondary" onClick={() => retry(t.id, t.prompt!)}>
                                  Try again
                                </Button>
                              )}
                            </div>
                          )}
                          {t.citations.length > 0 && (
                            <div className="flex flex-col gap-xs">
                              <h3 className="text-xs font-bold uppercase tracking-tight text-muted">Sources</h3>
                              <div className="flex flex-wrap gap-xs" aria-label="Citations">
                                {t.citations.map((c) => (
                                  <CitationChip
                                    key={`${c.chunk_id}-${c.start_line}-${c.end_line}`}
                                    citation={c}
                                    onOpen={openCitation}
                                  />
                                ))}
                              </div>
                            </div>
                          )}
                          {!t.streaming && t.text && !isWeakAnswer(t.text) && (
                            <div className="-ml-sm">
                              <CopyButton text={t.text} />
                            </div>
                          )}
                        </div>
                      </li>
                    ),
                  )}
                </ul>
              )}
              <div ref={endRef} className="scroll-mb-40" />
            </div>

            <form
              onSubmit={(e) => {
                e.preventDefault();
                send();
              }}
              className="sticky bottom-0 z-10 -mx-xs bg-bg-panel px-xs pb-xs pt-sm"
            >
              <div className="flex flex-col gap-xs rounded-field border border-line bg-bg-cream p-sm focus-within:border-accent">
                <label htmlFor="chat-input" className="sr-only">
                  Your question
                </label>
                <textarea
                  id="chat-input"
                  ref={composer}
                  value={input}
                  onChange={(e) => setInput(e.target.value)}
                  onKeyDown={(e) => {
                    if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
                      e.preventDefault();
                      send();
                    }
                  }}
                  maxLength={MAX_LEN}
                  rows={1}
                  disabled={busy}
                  placeholder={scoped ? `Ask about ${scoped.full_name}...` : "Ask about your code..."}
                  className="max-h-48 w-full resize-none bg-transparent px-xs py-xs text-ink placeholder:text-muted focus:outline-none disabled:opacity-60"
                />
                <div className="flex items-center justify-between gap-sm">
                  <p className="text-xs text-muted">
                    <span className="hidden sm:inline">Enter to send · Shift+Enter for a new line</span>
                    {input.length >= COUNTER_FROM && (
                      <span
                        data-testid="char-count"
                        className={"sm:ml-sm " + (input.length >= MAX_LEN ? "font-bold text-danger" : "")}
                      >
                        {input.length.toLocaleString("en-US")} / {MAX_LEN.toLocaleString("en-US")}
                      </span>
                    )}
                  </p>
                  {busy ? (
                    <Button type="button" size="sm" variant="secondary" onClick={() => abort.current?.abort()}>
                      Stop
                    </Button>
                  ) : (
                    <Button type="submit" size="sm" disabled={!input.trim() || signedOut}>
                      Send
                    </Button>
                  )}
                </div>
              </div>
            </form>
          </div>
        </div>
      </Panel>
      {sheet && (
        <Dialog onClose={() => setSheet(false)} labelledBy="history-title">
          <div className="flex flex-col gap-md">
            <div className="flex items-center justify-between">
              <h2 id="history-title" className="text-xl font-bold tracking-tight">
                History
              </h2>
              <Button type="button" variant="link" onClick={() => setSheet(false)} className="!no-underline">
                Close
              </Button>
            </div>
            {historyList}
          </div>
        </Dialog>
      )}
      {viewer && <CodeViewerDialog target={viewer} onClose={() => setViewer(null)} />}
    </main>
  );
}
