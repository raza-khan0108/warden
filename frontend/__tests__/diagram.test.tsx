import { afterEach, beforeEach, describe, expect, test, vi } from "vitest";
import { cleanup, render, screen, waitFor } from "@testing-library/react";

const mm = vi.hoisted(() => ({
  initialize: vi.fn(),
  parse: vi.fn(async (_s: string) => true),
  render: vi.fn(async (_id: string, _s: string) => ({ svg: "<svg data-x='1'></svg>" })),
}));
vi.mock("mermaid", () => ({ default: mm }));

import DiagramPage from "../app/orgs/[orgId]/repos/[repoId]/diagram/page";
import { MermaidDiagram } from "../components/MermaidDiagram";
import { API } from "../lib/api";

const B = `${API}/orgs/o1`;
const diagram = (o = {}) => ({ mermaid: "flowchart TD\n a-->b", nodes: 2, edges: 1, truncated: false, sha: "abcdef1234567", run_id: "x", ...o });

function setup(status: number, body: unknown) {
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string) => {
      if (url === `${B}/repos`) return { ok: true, status: 200, json: async () => [{ id: "r1", full_name: "acme/api" }] };
      if (url === `${B}/repos/r1/diagram`) return { ok: status < 400, status, json: async () => body };
      throw new Error(`unmocked ${url}`);
    }),
  );
}
beforeEach(() => {
  mm.parse.mockImplementation(async () => true);
  mm.render.mockImplementation(async () => ({ svg: "<svg data-x='1'></svg>" }));
});
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.clearAllMocks();
});

describe("MermaidDiagram", () => {
  test("initializes strictly, parses first, renders svg", async () => {
    render(<MermaidDiagram source="flowchart TD\n a-->b" />);
    await waitFor(() => expect(screen.getByTestId("mermaid-svg")).toBeTruthy());
    expect(mm.initialize).toHaveBeenCalledWith(expect.objectContaining({ startOnLoad: false, securityLevel: "strict" }));
    expect(mm.parse.mock.invocationCallOrder[0]).toBeLessThan(mm.render.mock.invocationCallOrder[0]);
  });

  test("invalid source shows error panel with raw source, never renders", async () => {
    mm.parse.mockImplementation(async () => {
      throw new Error("Parse error");
    });
    render(<MermaidDiagram source={"flowchart TD\n <script>"} />);
    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toContain("could not be rendered");
    expect(alert.querySelector("details pre")?.textContent).toBe("flowchart TD\n <script>");
    expect(mm.render).not.toHaveBeenCalled();
  });

  test("render ids are unique", async () => {
    render(
      <>
        <MermaidDiagram source="flowchart TD\n a-->b" />
        <MermaidDiagram source="flowchart TD\n c-->d" />
      </>,
    );
    await waitFor(() => expect(mm.render).toHaveBeenCalledTimes(2));
    expect(mm.render.mock.calls[0][0]).not.toBe(mm.render.mock.calls[1][0]);
  });
});

describe("diagram page", () => {
  test("loading then success with counts and truncated note", async () => {
    setup(200, diagram({ truncated: true }));
    render(<DiagramPage params={{ orgId: "o1", repoId: "r1" }} />);
    expect(screen.getByText("Loading diagram...")).toBeTruthy();
    await waitFor(() => expect(screen.getByTestId("mermaid-svg")).toBeTruthy());
    expect(screen.getByText("acme/api")).toBeTruthy();
    expect(screen.getByText(/most connected parts/)).toBeTruthy();
    expect(screen.getByText("abcdef1")).toBeTruthy();
    expect(screen.getByText("2").parentElement?.textContent).toContain("2 nodes");
    expect(screen.getByText("1").parentElement?.textContent).toContain("1 edges");
  });

  test("409 shows empty state with the backend message", async () => {
    setup(409, { detail: "Repository is not indexed yet" });
    render(<DiagramPage params={{ orgId: "o1", repoId: "r1" }} />);
    expect(await screen.findByText("Diagram not available yet")).toBeTruthy();
    expect(screen.getByText("Repository is not indexed yet")).toBeTruthy();
  });

  test("404 and 500 show danger errors", async () => {
    setup(404, { detail: "x" });
    render(<DiagramPage params={{ orgId: "o1", repoId: "r1" }} />);
    expect((await screen.findByRole("alert")).textContent).toContain("not found");
    cleanup();
    setup(500, { detail: "kaboom" });
    render(<DiagramPage params={{ orgId: "o1", repoId: "r1" }} />);
    expect((await screen.findByRole("alert")).textContent).toBe("kaboom");
  });

  test("invalid mermaid source falls to error panel", async () => {
    mm.parse.mockImplementation(async () => {
      throw new Error("bad");
    });
    setup(200, diagram());
    render(<DiagramPage params={{ orgId: "o1", repoId: "r1" }} />);
    expect((await screen.findByRole("alert")).textContent).toContain("could not be rendered");
  });
});
