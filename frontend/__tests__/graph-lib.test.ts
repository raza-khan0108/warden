import { describe, expect, test } from "vitest";
import {
  POLL_BASE_MS,
  POLL_CAP_MS,
  POLL_MAX_MS,
  failureText,
  nextPollDelay,
  showMoreAvailable,
  truncationText,
  viewFor,
} from "../lib/graph";
import type { GraphOut, GraphResponse } from "../lib/viewer";

const g = (x: Partial<GraphOut> = {}): GraphOut => ({
  sha: "a", truncated: false, total_modules: 10, total_edges: 3, nodes: [], edges: [], folders: [], ...x,
});
const r = (x: Partial<GraphResponse> = {}): GraphResponse => ({
  status: "ready", stale: false, sha: "a", graph_sha: "a", graph: g(), error: null, default_limit: 400, max_limit: 2000, ...x,
});

describe("viewFor", () => {
  test("maps statuses", () => {
    expect(viewFor(null)).toBe("loading");
    expect(viewFor(r())).toBe("ready");
    expect(viewFor(r({ status: "building", graph: null }))).toBe("loading");
    expect(viewFor(r({ status: "building", stale: true }))).toBe("updating");
    expect(viewFor(r({ status: "failed", graph: null }))).toBe("failed");
  });
});

describe("nextPollDelay", () => {
  test("polls only while building", () => {
    expect(nextPollDelay("ready", 0, 0)).toBeNull();
    expect(nextPollDelay("failed", 0, 0)).toBeNull();
    expect(nextPollDelay(null, 0, 0)).toBeNull();
    expect(nextPollDelay("building", 0, 0)).toBe(POLL_BASE_MS);
  });
  test("backs off and caps", () => {
    expect(nextPollDelay("building", 0, 3)!).toBeGreaterThan(POLL_BASE_MS);
    expect(nextPollDelay("building", 0, 50)).toBe(POLL_MAX_MS);
  });
  test("stops after the time cap", () => {
    expect(nextPollDelay("building", POLL_CAP_MS, 1)).toBeNull();
  });
});

describe("text helpers", () => {
  test("truncation and show-more", () => {
    const t = g({ truncated: true, can_show_more: true, total_modules: 99, nodes: new Array(5).fill(null) });
    expect(truncationText(t)).toBe("Showing 5 of 99 modules");
    expect(showMoreAvailable(t)).toBe(true);
    expect(showMoreAvailable(g({ truncated: true, can_show_more: false }))).toBe(false);
    expect(showMoreAvailable(g({ can_show_more: true }))).toBe(false);
    expect(showMoreAvailable(null)).toBe(false);
  });
  test("failure text falls back", () => {
    expect(failureText(r({ status: "failed", error: "boom" }))).toBe("boom");
    expect(failureText(r({ status: "failed", error: null }))).toMatch(/failed/);
  });
});
