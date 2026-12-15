import type { ConversationOut } from "../lib/chat";
import { RelativeTime } from "./RelativeTime";
import { Skeleton } from "./Skeleton";
import { EmptyRow } from "./EmptyRow";

/** List of past conversations. `conversations === null` means loading. */
export function ChatHistory({
  conversations,
  error,
  activeId,
  repoNames,
  openError,
  onOpen,
  onRetry,
}: {
  conversations: ConversationOut[] | null;
  error: boolean;
  activeId?: string;
  repoNames: Record<string, string>;
  openError?: string | null;
  onOpen: (id: string) => void;
  onRetry: () => void;
}) {
  return (
    <div className="flex flex-col gap-xs">
      {openError && (
        <p role="alert" className="bg-danger-tint rounded-field px-md py-sm text-sm font-bold text-danger">
          {openError}
        </p>
      )}
      {error ? (
        <div className="flex flex-col items-start gap-xs text-sm text-muted">
          <p>History is unavailable right now.</p>
          <button type="button" onClick={onRetry} className="font-bold text-accent underline hover:text-accent-hover">
            Try again
          </button>
        </div>
      ) : conversations === null ? (
        <div role="status" aria-label="Loading history" className="flex flex-col gap-xs">
          <Skeleton className="h-12" />
          <Skeleton className="h-12" />
          <Skeleton className="h-12" />
        </div>
      ) : conversations.length === 0 ? (
        <EmptyRow label="No past chats yet" />
      ) : (
        <ul className="flex flex-col gap-xs md:max-h-[60vh] md:overflow-y-auto md:pr-xs">
          {conversations.map((c) => (
            <li key={c.id}>
              <button
                type="button"
                data-testid="history-item"
                aria-current={c.id === activeId ? "true" : undefined}
                onClick={() => onOpen(c.id)}
                className={
                  "flex w-full flex-col items-start gap-xs rounded-field px-md py-sm text-left hover:bg-bg-card focus:outline-none focus-visible:ring-2 focus-visible:ring-accent " +
                  (c.id === activeId ? "bg-bg-card outline outline-2 -outline-offset-2 outline-accent" : "bg-bg-cream")
                }
              >
                <span className="line-clamp-2 break-words text-sm font-bold">{c.title || "Untitled chat"}</span>
                <span className="flex flex-wrap gap-x-xs text-xs text-muted">
                  {c.repository_id && repoNames[c.repository_id] && <span>{repoNames[c.repository_id]} ·</span>}
                  <RelativeTime iso={c.updated_at} />
                </span>
              </button>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
