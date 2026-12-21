import { afterEach, beforeEach, describe, expect, test, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";

// Fake ELK: stacks children vertically, recursively, so layout is deterministic.
vi.mock("elkjs/lib/elk.bundled.js", () => {
  type N = { id: string; width?: number; height?: number; x?: number; y?: number; children?: N[] };
  const place = (n: N): void => {
    let y = n.children?.some((c) => c.children) !== undefined ? 44 : 44;
    let w = 0;
    for (const c of n.children ?? []) {
      if (c.children) place(c);
      c.x = 16;
      c.y = y;
      y += (c.height ?? 40) + 14;
      w = Math.max(w, c.width ?? 190);
    }
    if (n.children) {
      n.width = n.width ?? w + 32;
      n.height = n.height ?? y + 16;
    }
  };
  class FakeElk {
    async layout(root: N) {
      place(root);
      return root;
    }
  }
  return { default: FakeElk };
});

// jsdom has no layout, so MiniMap divides by a zero viewport; React Flow itself is real.
vi.mock("@xyflow/react", async (orig) => ({
  ...(await orig<typeof import("@xyflow/react")>()),
  MiniMap: () => null,
}));

class RO {
  observe() {}
  unobserve() {}
  disconnect() {}
}
(globalThis as unknown as { DOMMatrixReadOnly: unknown }).DOMMatrixReadOnly = class {
  m22 = 1;
  constructor(_t?: string) {}
};

import DiagramPage from "../app/orgs/[orgId]/repos/[repoId]/diagram/page";
import { API } from "../lib/api";
import * as exp from "../components/diagram/export";
import { buildMermaid, buildModel, defaultCollapsed, effectiveCollapsed, matchSet } from "../components/diagram/model";
import type { GraphOut } from "../lib/viewer";

const B = `${API}/orgs/o1`;

function fixture(extra: Partial<GraphOut> = {}): GraphOut {
  const mk = (path: string, language = "python", ins = 0, outs = 0, defs: GraphOut["nodes"][0]["definitions"] = []) => ({
    id: path,
    path,
    label: path.split("/").pop()!,
    folder: path.includes("/") ? path.split("/").slice(0, -1).join("/") : "",
    language,
    in_degree: ins,
    out_degree: outs,
    definitions: defs,
  });
  return {
    sha: "abcdef1234567",
    truncated: false,
    total_modules: 5,
    total_edges: 4,
    nodes: [
      mk("app/main.py", "python", 0, 2, [{ name: "create_app", kind: "function", start_line: 10, end_line: 30 }]),
      mk("app/db.py", "python", 2, 1),
      mk("lib/util.ts", "typescript", 2, 0),
      mk("lib/api.ts", "typescript", 0, 1),
      mk("setup.py", "python", 0, 0),
    ],
    edges: [
      { source: "app/main.py", target: "app/db.py" },
      { source: "app/main.py", target: "lib/util.ts" },
      { source: "app/db.py", target: "lib/util.ts" },
      { source: "lib/api.ts", target: "app/db.py" },
    ],
    folders: [
      { id: "app", label: "app", count: 2 },
      { id: "lib", label: "lib", count: 2 },
    ],
    ...extra,
  };
}

function setup(status: number, body: unknown, overview?: { status: number; body: unknown }) {
  const f = vi.fn(async (url: string, init?: RequestInit) => {
    if (url === `${B}/repos`) return { ok: true, status: 200, json: async () => [{ id: "r1", full_name: "acme/api" }] };
    if (url.split("?")[0] === `${B}/repos/r1/graph`) {
      const b = status < 400 && body && (body as { nodes?: unknown }).nodes ? { status: "ready", stale: false, sha: "abcdef1234567", graph_sha: "abcdef1234567", graph: body, error: null, default_limit: 400, max_limit: 2000 } : body;
      return { ok: status < 400, status, json: async () => b };
    }
    if (url === `${B}/repos/r1/diagram/overview` && init?.method === "POST" && overview)
      return { ok: overview.status < 400, status: overview.status, json: async () => overview.body };
    throw new Error(`unmocked ${url}`);
  });
  vi.stubGlobal("fetch", f);
  return f;
}
const P = { orgId: "o1", repoId: "r1" };
const arch = {
  actor: { label: "Engineer" },
  layers: [
    { id: "api", title: "API Layer", nodes: [{ id: "routes", name: "Routes", path: "app/api/routes.py" }, { id: "svc", name: "Services", path: "app/services" }] },
    { id: "data", title: "Data Layer", nodes: [{ id: "db", name: "Database", path: "app/db.py" }] },
  ],
  externals: [{ id: "gh", name: "GitHub", path: null }],
  edges: [
    { source: "actor", target: "routes", label: "calls", style: "solid" },
    { source: "routes", target: "svc", label: "delegates", style: "solid" },
    { source: "svc", target: "db", label: "persists", style: "dotted" },
    { source: "svc", target: "gh", label: "syncs", style: "dotted" },
  ],
};
const overviewOk = (o = {}) => ({
  arch,
  source: "ai",
  provider: "groq",
  model: "llama",
  cached: false,
  sha: "abcdef1234567",
  message: null,
  ...o,
});
beforeEach(() => {
  vi.stubGlobal("ResizeObserver", RO);
});
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.clearAllMocks();
});

const nodeLabels = () => screen.queryAllByTestId("file-node").map((n) => n.textContent ?? "");
const expandAll = async () => {
  fireEvent.click(screen.getByRole("button", { name: "Expand all" }));
  await waitFor(() => expect(screen.getAllByTestId("file-node").length).toBe(5));
};

describe("model helpers", () => {
  test("large graphs start collapsed, small ones expanded", () => {
    expect(defaultCollapsed(fixture()).size).toBe(0);
    const big = fixture({
      nodes: Array.from({ length: 45 }, (_, i) => ({
        id: `d${i % 6}/f${i}.py`, path: `d${i % 6}/f${i}.py`, label: `f${i}.py`, folder: `d${i % 6}`,
        language: "python", in_degree: 0, out_degree: 0, definitions: [],
      })),
      folders: Array.from({ length: 6 }, (_, i) => ({ id: `d${i}`, label: `d${i}`, count: 8 })),
    });
    expect(defaultCollapsed(big).size).toBe(6);
  });

  test("collapsing a folder aggregates edges and drops internal ones", () => {
    const g = fixture();
    const m = buildModel(g, new Set(["app"]));
    expect(m.files.map((f) => f.id).sort()).toEqual(["lib/api.ts", "lib/util.ts", "setup.py"]);
    const toUtil = m.edges.find((e) => e.source === "folder:app" && e.target === "lib/util.ts");
    expect(toUtil?.count).toBe(2); // main->util and db->util
    expect(m.edges.find((e) => e.source === "lib/api.ts" && e.target === "folder:app")?.count).toBe(1);
    expect(m.edges.some((e) => e.source === e.target)).toBe(false);
  });

  test("search does not open folders when that would show a hairball", () => {
    const nodes = Array.from({ length: 140 }, (_, i) => ({
      id: `d${i % 2}/f${i}.py`, path: `d${i % 2}/f${i}.py`, label: `f${i}.py`, folder: `d${i % 2}`,
      language: "python", in_degree: 0, out_degree: 0, definitions: [],
    }));
    const g = fixture({ nodes, edges: [], folders: [{ id: "d0", label: "d0", count: 70 }, { id: "d1", label: "d1", count: 70 }] });
    const collapsed = new Set(["d0", "d1"]);
    expect(effectiveCollapsed(g, collapsed, matchSet(g, "f0.py")).size).toBe(2);
    expect(effectiveCollapsed(fixture(), new Set(["app"]), matchSet(fixture(), "main")).size).toBe(0);
  });

  test("search matches path or label, mermaid text escapes syntax", () => {
    const g = fixture();
    expect(Array.from(matchSet(g, "UTIL"))).toEqual(["lib/util.ts"]);
    expect(matchSet(g, "  ").size).toBe(0);
    const m = buildMermaid(buildModel(g, new Set(["lib"])));
    expect(m.startsWith("flowchart LR")).toBe(true);
    expect(m).toContain("lib (2 files)");
    expect(m).toContain("-->");
  });
});

describe("diagram page: graph tab", () => {
  test("loading, then nodes and counts, truncated note", async () => {
    setup(200, fixture({ truncated: true, total_modules: 99, total_edges: 300 }));
    render(<DiagramPage params={P} />);
    expect(screen.getByText("Loading diagram...")).toBeTruthy();
    await waitFor(() => expect(screen.getAllByTestId("file-node").length).toBe(5));
    expect(screen.getByText("acme/api")).toBeTruthy();
    expect(screen.getByText("Showing 5 of 99 modules")).toBeTruthy();
    expect(screen.getByText("abcdef1")).toBeTruthy();
    expect(nodeLabels().some((t) => t.includes("main.py"))).toBe(true);
    expect(screen.getAllByTestId("folder-node").length).toBe(2);
    expect(screen.getByText("imports", { selector: "span:not([class])" }).parentElement?.textContent).toContain("4 imports"); // edge DOM needs real handle measurement, covered by model tests
    expect(screen.getByTestId("graph-legend")).toBeTruthy();
  });

  test("search filters to matches and reports the count", async () => {
    setup(200, fixture());
    render(<DiagramPage params={P} />);
    await waitFor(() => expect(screen.getAllByTestId("file-node").length).toBe(5));
    fireEvent.change(screen.getByRole("searchbox"), { target: { value: "util" } });
    await waitFor(() => expect(screen.getByText("1 match")).toBeTruthy());
    const nodes = screen.getAllByTestId("file-node");
    expect(nodes.filter((n) => n.dataset.match === "true").length).toBe(1);
    fireEvent.change(screen.getByRole("searchbox"), { target: { value: "zzz" } });
    expect(await screen.findByText(/No files match/)).toBeTruthy();
  });

  test("large visible graphs show the expand-one-at-a-time note", async () => {
    const nodes = Array.from({ length: 105 }, (_, i) => ({
      id: `d/f${i}.py`, path: `d/f${i}.py`, label: `f${i}.py`, folder: "d",
      language: "python", in_degree: 0, out_degree: 0, definitions: [],
    }));
    setup(200, fixture({ nodes, edges: [], folders: [{ id: "d", label: "d", count: 105 }] }));
    render(<DiagramPage params={P} />);
    await waitFor(() => expect(screen.getAllByTestId("folder-node").length).toBe(1));
    expect(screen.queryByRole("note")).toBeNull(); // starts collapsed
    fireEvent.click(screen.getByRole("button", { name: "Expand all" }));
    expect((await screen.findByRole("note")).textContent).toContain("expand folders one at a time");
  });

  test("collapse all then expand all changes the visible files", async () => {
    setup(200, fixture());
    render(<DiagramPage params={P} />);
    await waitFor(() => expect(screen.getAllByTestId("file-node").length).toBe(5));
    fireEvent.click(screen.getByRole("button", { name: "Collapse all" }));
    await waitFor(() => expect(screen.getAllByTestId("file-node").length).toBe(1)); // setup.py only
    expect(screen.getAllByTestId("folder-node").every((f) => f.dataset.collapsed === "true")).toBe(true);
    await expandAll();
  });

  test("selecting a node opens the panel; Open code builds the ViewerTarget; definition passes lines", async () => {
    const f = setup(200, fixture());
    render(<DiagramPage params={P} />);
    await waitFor(() => expect(screen.getAllByTestId("file-node").length).toBe(5));
    const main = screen.getAllByTestId("file-node").find((n) => n.textContent?.includes("main.py"))!;
    fireEvent.click(main);
    const panel = await screen.findByTestId("side-panel");
    expect(within(panel).getByText("app/main.py")).toBeTruthy();
    expect(within(panel).getByText("2 imports")).toBeTruthy();
    expect(within(panel).getByRole("button", { name: "app/db.py" })).toBeTruthy(); // imports list is clickable
    f.mockImplementation(async (url: string) => {
      if (String(url).includes("/file?")) {
        expect(String(url)).toContain("path=app%2Fmain.py");
        expect(String(url)).toContain("sha=abcdef1234567");
        return { ok: true, status: 200, json: async () => ({ path: "app/main.py", sha: "abcdef1234567", content: "x\ny", language: "python", line_count: 2, stale: false, repo: "acme/api" }) };
      }
      throw new Error("unmocked " + url);
    });
    fireEvent.click(within(panel).getByRole("button", { name: "Open code" }));
    await screen.findByRole("dialog");
    expect(f.mock.calls.some((c) => String(c[0]).includes("/file?path=app%2Fmain.py&sha=abcdef1234567"))).toBe(true);
  });

  test("Escape clears selection", async () => {
    setup(200, fixture());
    render(<DiagramPage params={P} />);
    await waitFor(() => expect(screen.getAllByTestId("file-node").length).toBe(5));
    fireEvent.click(screen.getAllByTestId("file-node")[0]);
    await screen.findByTestId("side-panel");
    fireEvent.keyDown(screen.getByTestId("graph-canvas"), { key: "Escape" });
    await waitFor(() => expect(screen.queryByTestId("side-panel")).toBeNull());
  });

  test("export handlers are called and mermaid is copied", async () => {
    setup(200, fixture());
    const dl = vi.spyOn(exp, "downloadBlob").mockImplementation(() => {});
    const png = vi.spyOn(exp, "svgToPng").mockResolvedValue(new Blob(["x"]));
    const clip = vi.fn(async () => {});
    vi.stubGlobal("navigator", { ...navigator, clipboard: { writeText: clip } });
    render(<DiagramPage params={P} />);
    await waitFor(() => expect(screen.getAllByTestId("file-node").length).toBe(5));
    fireEvent.click(screen.getByRole("button", { name: "SVG" }));
    await waitFor(() => expect(dl).toHaveBeenCalledTimes(1));
    expect(dl.mock.calls[0][1]).toMatch(/\.svg$/);
    fireEvent.click(screen.getByRole("button", { name: "PNG" }));
    await waitFor(() => expect(png).toHaveBeenCalled());
    await waitFor(() => expect(dl).toHaveBeenCalledTimes(2));
    fireEvent.click(screen.getByRole("button", { name: "Copy Mermaid" }));
    await waitFor(() => expect(clip).toHaveBeenCalled());
    expect((clip.mock.calls[0] as unknown as string[])[0]).toMatch(/^flowchart LR/);
    dl.mockRestore();
    png.mockRestore();
  });

  test("localStorage failure does not break rendering", async () => {
    const get = vi.spyOn(Storage.prototype, "getItem").mockImplementation(() => {
      throw new Error("denied");
    });
    const set = vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
      throw new Error("denied");
    });
    setup(200, fixture());
    render(<DiagramPage params={P} />);
    await waitFor(() => expect(screen.getAllByTestId("file-node").length).toBe(5));
    fireEvent.click(screen.getByRole("button", { name: "Collapse all" })); // saving throws, must not crash
    await waitFor(() => expect(screen.getAllByTestId("file-node").length).toBe(1));
    get.mockRestore();
    set.mockRestore();
  });

  test("empty graph shows EmptyRow", async () => {
    setup(200, fixture({ nodes: [], edges: [], folders: [] }));
    render(<DiagramPage params={P} />);
    expect(await screen.findByText("Nothing to draw for this repository")).toBeTruthy();
  });

  test("409 shows empty state with the backend message", async () => {
    setup(409, { detail: "Repository is not indexed yet" });
    render(<DiagramPage params={P} />);
    expect(await screen.findByText("Diagram not available yet")).toBeTruthy();
    expect(screen.getByText("Repository is not indexed yet")).toBeTruthy();
  });

  test("401 shows sign-in; 404 and 500 show danger errors", async () => {
    setup(401, { detail: "x" });
    render(<DiagramPage params={P} />);
    expect(await screen.findByText("Sign in with GitHub")).toBeTruthy();
    cleanup();
    setup(404, { detail: "x" });
    render(<DiagramPage params={P} />);
    expect((await screen.findByRole("alert")).textContent).toContain("not found");
    cleanup();
    setup(500, { detail: "kaboom" });
    render(<DiagramPage params={P} />);
    expect((await screen.findByRole("alert")).textContent).toBe("kaboom");
  });
});

describe("diagram page: AI overview tab", () => {
  async function openAi(overview?: { status: number; body: unknown }) {
    setup(200, fixture(), overview);
    render(<DiagramPage params={P} />);
    fireEvent.click(screen.getByRole("tab", { name: "AI overview" }));
    return screen.findByRole("button", { name: "Generate overview" });
  }

  test("idle state warns it may be wrong", async () => {
    await openAi();
    expect(screen.getByText(/AI-generated and may be wrong/)).toBeTruthy();
    expect(screen.queryByTestId("file-node")).toBeNull();
  });

  test("loading then ok renders layers, nodes, edge labels, provider, cached badge, regenerate", async () => {
    const btn = await openAi({ status: 200, body: overviewOk({ cached: true }) });
    fireEvent.click(btn);
    expect(screen.getByText("Generating overview...")).toBeTruthy();
    await waitFor(() => expect(screen.getAllByTestId("arch-node").length).toBe(4));
    expect(screen.getAllByTestId("layer-node").length).toBe(2);
    expect(screen.getByText("API Layer")).toBeTruthy();
    expect(screen.getByTestId("actor-node").textContent).toContain("Engineer");
    expect(screen.getByText("app/api/routes.py")).toBeTruthy();
    expect(screen.getByTestId("arch-legend").textContent).toContain("Indirect");
    const conns = screen.getByRole("list", { name: "Connections" }).textContent ?? "";
    expect(conns).toContain("Routes delegates Services (direct)");
    expect(conns).toContain("Services persists Database (indirect)");
    expect(screen.getByText("groq / llama")).toBeTruthy();
    expect(screen.getByText("Cached")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Regenerate" })).toBeTruthy();
  });

  test("clicking a node opens the panel with edges; Open file only for file paths", async () => {
    fireEvent.click(await openAi({ status: 200, body: overviewOk() }));
    await waitFor(() => expect(screen.getAllByTestId("arch-node").length).toBe(4));
    const node = (t: string) => screen.getAllByTestId("arch-node").find((n) => n.textContent?.includes(t))!;
    fireEvent.click(node("Routes"));
    const panel = await screen.findByTestId("arch-panel");
    expect(within(panel).getByRole("button", { name: /Services/ }).textContent).toContain("delegates");
    expect(within(panel).getByRole("button", { name: "Open file" })).toBeTruthy();
    fireEvent.click(node("Services")); // folder path
    await waitFor(() => expect(within(screen.getByTestId("arch-panel")).getByText("app/services")).toBeTruthy());
    expect(within(screen.getByTestId("arch-panel")).queryByRole("button", { name: "Open file" })).toBeNull();
    fireEvent.keyDown(screen.getByTestId("arch-canvas"), { key: "Escape" });
    await waitFor(() => expect(screen.queryByTestId("arch-panel")).toBeNull());
  });

  test("empty arch shows the empty row", async () => {
    fireEvent.click(await openAi({ status: 200, body: overviewOk({ arch: { actor: null, layers: [], externals: [], edges: [] } }) }));
    expect(await screen.findByText("Nothing to draw for this repository")).toBeTruthy();
  });

  test("fallback note", async () => {
    fireEvent.click(await openAi({ status: 200, body: overviewOk({ source: "fallback", provider: null, model: null }) }));
    expect(await screen.findByText(/plain folder-level overview/)).toBeTruthy();
    expect(screen.getByText("Fallback")).toBeTruthy();
  });

  test("409 explains private repos cannot use free providers", async () => {
    fireEvent.click(await openAi({ status: 409, body: { detail: "no allowed provider" } }));
    expect(await screen.findByText(/Private repositories cannot use the free cloud providers/)).toBeTruthy();
  });

  test("429 shows the budget message", async () => {
    fireEvent.click(await openAi({ status: 429, body: { detail: "token_budget_exceeded: daily" } }));
    expect(await screen.findByText(/token_budget_exceeded: daily/)).toBeTruthy();
    expect(screen.getByText("Token budget reached")).toBeTruthy();
  });

  test("502 shows an error with retry", async () => {
    fireEvent.click(await openAi({ status: 502, body: { detail: "upstream down" } }));
    expect((await screen.findByRole("alert")).textContent).toBe("upstream down");
    expect(screen.getByRole("button", { name: "Try again" })).toBeTruthy();
  });
});
