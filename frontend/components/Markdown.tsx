import { Fragment, type ReactNode } from "react";
import { splitCitations, type Citation } from "../lib/chat";

/**
 * Small, safe Markdown renderer for model text (chat answers, review findings).
 * Builds React elements only: no HTML is ever injected, raw `<tags>` stay text, and links must
 * be http(s). Supports paragraphs, headings, fenced and inline code, bold, italic, lists,
 * quotes and links. Inline [path@sha:1-2] citation markers still become chips when `citations`
 * is given. An unterminated fence (a streaming answer) renders as code so far.
 */

type OnOpen = (c: Citation) => void;

const INLINE =
  /(`[^`\n]+`)|(\*\*[^*\n]+\*\*)|(\[[^\]\n]+\]\(https?:\/\/[^\s)]+\))|((?<![\w*])\*[^*\s][^*\n]*\*(?![\w*]))|((?<![\w])_[^_\s][^_\n]*_(?![\w]))/g;

function leaf(text: string, key: string, citations: Citation[], onOpen?: OnOpen): ReactNode {
  if (!citations.length || !onOpen) return text;
  return (
    <Fragment key={key}>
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
    </Fragment>
  );
}

export function renderInline(
  text: string,
  citations: Citation[] = [],
  onOpen?: OnOpen,
  keyPrefix = "i",
): ReactNode[] {
  const out: ReactNode[] = [];
  let last = 0;
  let n = 0;
  for (const m of text.matchAll(INLINE)) {
    const idx = m.index ?? 0;
    if (idx > last) out.push(leaf(text.slice(last, idx), `${keyPrefix}t${n++}`, citations, onOpen));
    const tok = m[0];
    const k = `${keyPrefix}${n++}`;
    if (m[1]) {
      out.push(
        <code key={k} className="rounded-sm bg-bg-cream px-1 py-0.5 font-mono text-[0.85em]">
          {tok.slice(1, -1)}
        </code>,
      );
    } else if (m[2]) {
      out.push(<strong key={k}>{renderInline(tok.slice(2, -2), citations, onOpen, k)}</strong>);
    } else if (m[3]) {
      const mm = /^\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)$/.exec(tok);
      out.push(
        mm ? (
          <a
            key={k}
            href={mm[2]}
            target="_blank"
            rel="noopener noreferrer"
            className="font-bold text-accent underline hover:text-accent-hover"
          >
            {mm[1]}
          </a>
        ) : (
          tok
        ),
      );
    } else {
      out.push(<em key={k}>{renderInline(tok.slice(1, -1), citations, onOpen, k)}</em>);
    }
    last = idx + tok.length;
  }
  if (last < text.length) out.push(leaf(text.slice(last), `${keyPrefix}t${n++}`, citations, onOpen));
  return out;
}

type Block =
  | { kind: "code"; lang: string; text: string }
  | { kind: "heading"; level: number; text: string }
  | { kind: "list"; ordered: boolean; start: number; items: string[] }
  | { kind: "quote"; text: string }
  | { kind: "rule" }
  | { kind: "para"; text: string };

const LIST_ITEM = /^\s{0,3}([-*+]|\d+[.)])\s+(.*)$/;

export function parseBlocks(src: string): Block[] {
  const lines = src.replace(/\r\n/g, "\n").split("\n");
  const blocks: Block[] = [];
  let i = 0;
  const para: string[] = [];
  const flush = () => {
    if (para.length) blocks.push({ kind: "para", text: para.join("\n") });
    para.length = 0;
  };
  while (i < lines.length) {
    const line = lines[i];
    const fence = /^\s{0,3}```\s*([\w+-]*)\s*$/.exec(line);
    if (fence) {
      flush();
      const body: string[] = [];
      i++;
      while (i < lines.length && !/^\s{0,3}```\s*$/.test(lines[i])) body.push(lines[i++]);
      i++; // closing fence (absent while streaming)
      blocks.push({ kind: "code", lang: fence[1], text: body.join("\n") });
      continue;
    }
    if (/^\s{0,3}([-*_])(\s*\1){2,}\s*$/.test(line) && para.length === 0) {
      blocks.push({ kind: "rule" });
      i++;
      continue;
    }
    const h = /^(#{1,4})\s+(.+?)\s*#*\s*$/.exec(line);
    if (h) {
      flush();
      blocks.push({ kind: "heading", level: h[1].length, text: h[2] });
      i++;
      continue;
    }
    const li = LIST_ITEM.exec(line);
    if (li) {
      flush();
      const ordered = /\d/.test(li[1]);
      const start = ordered ? parseInt(li[1], 10) : 1;
      const items: string[] = [];
      while (i < lines.length) {
        const m = LIST_ITEM.exec(lines[i]);
        if (!m || /\d/.test(m[1]) !== ordered) break;
        const item: string[] = [m[2]];
        const col = lines[i].length - m[2].length; // marker width: continuation lines drop exactly this
        const unindent = (l: string) => l.replace(new RegExp(`^ {0,${col}}`), "");
        i++;
        let fenceIndent: number | null = null; // indentation of the open fence line, if inside one
        while (i < lines.length) {
          const l = lines[i];
          if (/^\s*```/.test(l)) {
            // a fence line (open or close) always belongs to the item, and never ends it
            if (fenceIndent === null) {
              // only a fence indented to this item's content column belongs to it
              if (l.length - l.trimStart().length < col) break;
              const un = unindent(l);
              fenceIndent = un.length - un.trimStart().length;
              item.push(un);
            } else {
              item.push(l.replace(new RegExp(`^ {0,${fenceIndent}}`), "").replace(/^\s+```/, "```"));
              fenceIndent = null;
            }
            i++;
            continue;
          }
          if (fenceIndent !== null) {
            // code lines lose only the fence's own indentation, so the code keeps its shape
            item.push(l.replace(new RegExp(`^ {0,${col + fenceIndent}}`), ""));
            i++;
            continue;
          }
          // a sibling item starts at column 0-1; anything indented 2+ belongs to this item (nested)
          if (LIST_ITEM.test(l) && !/^\s{2,}/.test(l)) break;
          if (l.trim() === "") {
            // a blank line continues the item only if indented content follows
            let j = i;
            while (j < lines.length && lines[j].trim() === "") j++;
            if (j >= lines.length || !/^\s{2,}\S/.test(lines[j])) break;
            item.push("");
            i++;
            continue;
          }
          if (!/^\s{2,}\S/.test(l)) break;
          item.push(unindent(l));
          i++;
        }
        items.push(item.join("\n"));
        // blank lines between items of the same list
        let j = i;
        while (j < lines.length && lines[j].trim() === "") j++;
        const nxt = j < lines.length ? LIST_ITEM.exec(lines[j]) : null;
        if (nxt && /\d/.test(nxt[1]) === ordered) i = j;
      }
      blocks.push({ kind: "list", ordered, start, items });
      continue;
    }
    if (/^\s{0,3}>\s?/.test(line)) {
      flush();
      const q: string[] = [];
      while (i < lines.length && /^\s{0,3}>\s?/.test(lines[i])) q.push(lines[i++].replace(/^\s{0,3}>\s?/, ""));
      blocks.push({ kind: "quote", text: q.join("\n") });
      continue;
    }
    if (line.trim() === "") {
      flush();
      i++;
      continue;
    }
    para.push(line);
    i++;
  }
  flush();
  return blocks;
}

export function Markdown({
  text,
  citations = [],
  onOpenCitation,
  className = "",
}: {
  text: string;
  citations?: Citation[];
  onOpenCitation?: OnOpen;
  className?: string;
}) {
  const inline = (t: string, k: string) => renderInline(t, citations, onOpenCitation, k);
  return (
    <div className={`flex flex-col gap-sm break-words ${className}`}>
      {parseBlocks(text).map((b, bi) => {
        const k = `b${bi}`;
        switch (b.kind) {
          case "code":
            return (
              <pre
                key={k}
                data-lang={b.lang || undefined}
                className="overflow-x-auto rounded-field border border-line bg-bg-cream p-md font-mono text-xs leading-5"
              >
                <code>{b.text}</code>
              </pre>
            );
          case "heading":
            return (
              <p key={k} className="font-bold tracking-tight">
                {inline(b.text, k)}
              </p>
            );
          case "list": {
            const Tag = b.ordered ? "ol" : "ul";
            return (
              <Tag
                key={k}
                {...(b.ordered ? { start: b.start } : {})}
                className={`${b.ordered ? "list-decimal" : "list-disc"} flex flex-col gap-sm pl-lg`}
              >
                {b.items.map((it, ii) => (
                  <li key={ii}>
                    <Markdown
                      text={it}
                      citations={citations}
                      onOpenCitation={onOpenCitation}
                      className="gap-xs"
                    />
                  </li>
                ))}
              </Tag>
            );
          }
          case "rule":
            return <hr key={k} className="border-line" />;
          case "quote":
            return (
              <blockquote key={k} className="whitespace-pre-wrap border-l-4 border-line pl-md text-muted">
                {inline(b.text, k)}
              </blockquote>
            );
          default:
            return (
              <p key={k} className="whitespace-pre-wrap">
                {inline(b.text, k)}
              </p>
            );
        }
      })}
    </div>
  );
}
