"use client";

import { useEffect, useId, useState } from "react";

type State =
  | { kind: "loading" }
  | { kind: "ok"; svg: string }
  | { kind: "error"; message: string };

let counter = 0;

function token(name: string, fallback: string): string {
  if (typeof document === "undefined") return fallback;
  return getComputedStyle(document.documentElement).getPropertyValue(name).trim() || fallback;
}

/** Renders Mermaid source client-side. Invalid source shows a plain error panel with the raw text. */
export function MermaidDiagram({ source }: { source: string }) {
  const reactId = useId().replace(/[^a-zA-Z0-9]/g, "");
  const [state, setState] = useState<State>({ kind: "loading" });

  useEffect(() => {
    let live = true;
    setState({ kind: "loading" });
    (async () => {
      try {
        const mod = await import("mermaid");
        const mermaid = mod.default;
        mermaid.initialize({
          startOnLoad: false,
          securityLevel: "strict",
          theme: "base",
          themeVariables: {
            fontFamily: token("--font-sans", "sans-serif"),
            primaryColor: token("--bg-card", "#FFFFE5"),
            primaryTextColor: token("--text-dark", "#1A1A17"),
            primaryBorderColor: token("--accent", "#E86A30"),
            lineColor: token("--bg-dark", "#26271F"),
            secondaryColor: token("--bg-hatch", "#E9ECCF"),
            tertiaryColor: token("--bg-cream", "#DADBBB"),
          },
        });
        await mermaid.parse(source);
        const { svg } = await mermaid.render(`mermaid-${reactId}-${++counter}`, source);
        if (live) setState({ kind: "ok", svg });
      } catch (e) {
        if (live) setState({ kind: "error", message: (e as Error)?.message || "Invalid diagram source." });
      }
    })();
    return () => {
      live = false;
    };
  }, [source, reactId]);

  if (state.kind === "error") {
    return (
      <div role="alert" className="flex flex-col gap-sm rounded-card bg-bg-card p-lg">
        <p className="font-bold text-danger">The diagram could not be rendered.</p>
        <details>
          <summary className="cursor-pointer text-sm font-bold">Show raw source</summary>
          <pre className="mt-sm overflow-auto whitespace-pre-wrap font-mono text-xs">{source}</pre>
        </details>
      </div>
    );
  }
  if (state.kind === "loading") return <p>Rendering diagram...</p>;
  return (
    <div
      data-testid="mermaid-svg"
      className="overflow-auto rounded-card bg-bg-card p-lg"
      // SVG is produced by mermaid with securityLevel "strict" (sanitised); source is plain text from our API.
      dangerouslySetInnerHTML={{ __html: state.svg }}
    />
  );
}
