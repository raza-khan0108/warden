import { afterEach, describe, expect, test } from "vitest";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { DiffView, classifyDiffLine } from "../components/DiffView";

afterEach(cleanup);

const DIFF = [
  "diff --git a/a.py b/a.py",
  "--- a/a.py",
  "+++ b/a.py",
  "@@ -1,3 +1,3 @@",
  " keep",
  "-old line",
  "+new line",
].join("\n");

describe("DiffView", () => {
  test("classifies lines", () => {
    expect(classifyDiffLine("diff --git a/x b/x")).toBe("file");
    expect(classifyDiffLine("--- a/x")).toBe("file");
    expect(classifyDiffLine("+++ b/x")).toBe("file");
    expect(classifyDiffLine("@@ -1 +1 @@")).toBe("hunk");
    expect(classifyDiffLine("+x")).toBe("add");
    expect(classifyDiffLine("-x")).toBe("del");
    expect(classifyDiffLine(" x")).toBe("ctx");
  });

  test("renders added, removed, context rows with tokens", () => {
    render(<DiffView diff={DIFF} />);
    const kinds = Array.from(document.querySelectorAll("[data-kind]")).map((e) => e.getAttribute("data-kind"));
    expect(kinds).toEqual(["file", "file", "file", "hunk", "ctx", "del", "add"]);
    expect(document.querySelector('[data-kind="add"]')!.className).toContain("bg-accent/15");
    expect(document.querySelector('[data-kind="del"]')!.className).toContain("bg-danger-tint");
    expect(screen.getByText("new line")).toBeTruthy();
  });

  test("large diffs show a page and Show more reveals the rest", () => {
    const big = Array.from({ length: 1000 }, (_, i) => `+line ${i}`).join("\n");
    render(<DiffView diff={big} pageSize={400} />);
    expect(document.querySelectorAll("[data-kind]")).toHaveLength(400);
    expect(screen.getByText("600 more lines")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Show more" }));
    expect(document.querySelectorAll("[data-kind]")).toHaveLength(800);
    fireEvent.click(screen.getByRole("button", { name: "Show more" }));
    expect(document.querySelectorAll("[data-kind]")).toHaveLength(1000);
    expect(screen.queryByRole("button", { name: "Show more" })).toBeNull();
  });

  test("null diff shows unavailable message and PR link", () => {
    render(<DiffView diff={null} prUrl="https://github.com/a/b/pull/1" />);
    expect(screen.getByText("Diff not available")).toBeTruthy();
    const a = screen.getByRole("link", { name: /view the diff on github/i });
    expect(a.getAttribute("href")).toBe("https://github.com/a/b/pull/1");
    expect(a.getAttribute("rel")).toContain("noopener");
    expect(a.getAttribute("target")).toBe("_blank");
  });

  test("HTML in the diff stays text", () => {
    render(<DiffView diff={'+<img src=x onerror="alert(1)"><script>boom()</script>'} />);
    expect(document.querySelector("img")).toBeNull();
    expect(document.querySelector("script")).toBeNull();
    expect(screen.getByText(/<script>boom\(\)<\/script>/)).toBeTruthy();
  });

  test("truncated flag explains the cut", () => {
    render(<DiffView diff="+a" truncated prUrl="https://x.test/pr" />);
    expect(screen.getByText(/cut off/)).toBeTruthy();
  });
});
