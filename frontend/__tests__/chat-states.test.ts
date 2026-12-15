import { describe, expect, test } from "vitest";
import {
  citationChipLabel,
  citationTarget,
  describeChatError,
  sourceTypesFor,
  type Citation,
} from "../lib/chat";

const base: Citation = {
  path: "a.py",
  sha: "abcdef1234",
  start_line: 1,
  end_line: 2,
  repository_id: "r1",
  repo: "o/r",
  chunk_id: "c1",
  source_type: "code",
  url: null,
};

describe("describeChatError", () => {
  test("token budget shows the reset time", () => {
    const v = describeChatError({ status: 429, code: "token_budget_exceeded", resetAt: "2026-12-15T00:00:00Z", message: "x" }, "en-US");
    expect(v.kind).toBe("budget");
    expect(v.retryable).toBe(false);
    expect(v.message).toContain("2026");
    expect(v.message).toContain("resets");
  });
  test("budget without a valid reset time still renders", () => {
    expect(describeChatError({ status: 429, code: "token_budget_exceeded", resetAt: "nope" }).message).toContain("resets");
  });
  test("no_provider is not retryable", () => {
    const v = describeChatError({ code: "no_provider", message: "m" });
    expect(v.kind).toBe("no_provider");
    expect(v.retryable).toBe(false);
    expect(v.message.toLowerCase()).toContain("configure");
  });
  test("providers_unavailable and rate_limited are retryable busy states", () => {
    for (const code of ["providers_unavailable", "rate_limited"]) {
      const v = describeChatError({ code });
      expect(v.kind).toBe("busy");
      expect(v.retryable).toBe(true);
    }
  });
  test("provider_auth is distinct and not retryable", () => {
    const v = describeChatError({ code: "provider_auth" });
    expect(v.kind).toBe("provider_auth");
    expect(v.retryable).toBe(false);
  });
  test("embedding mismatch via code or 409 keeps backend detail", () => {
    expect(describeChatError({ status: 409, code: "embedding_mismatch", message: "Re-index" })).toMatchObject({ kind: "embedding_mismatch", message: "Re-index" });
    expect(describeChatError({ status: 409 }).kind).toBe("embedding_mismatch");
  });
  test("404, auth, generic", () => {
    expect(describeChatError({ status: 404, code: "not_found" }).kind).toBe("not_found");
    expect(describeChatError({ status: 401 }).kind).toBe("signed_out");
    const g = describeChatError({ code: "chat_failed", message: "LLM failed", retryable: false });
    expect(g).toMatchObject({ kind: "generic", message: "LLM failed", retryable: false });
    expect(describeChatError({ status: 500, code: "search_error" }).kind).toBe("generic");
  });
});

describe("citation routing", () => {
  test("issue and pr with https url go external", () => {
    expect(citationTarget({ source_type: "issue", url: "https://github.com/o/r/issues/4" })).toEqual({ kind: "external", url: "https://github.com/o/r/issues/4" });
    expect(citationTarget({ source_type: "pr", url: "https://github.com/o/r/pull/9" }).kind).toBe("external");
  });
  test("code, doc, missing type stay in the viewer", () => {
    expect(citationTarget({ source_type: "code", url: null }).kind).toBe("viewer");
    expect(citationTarget({ source_type: "doc", url: null }).kind).toBe("viewer");
    expect(citationTarget({ url: null }).kind).toBe("viewer");
  });
  test("non-https or missing url never goes external", () => {
    expect(citationTarget({ source_type: "issue", url: "javascript:alert(1)" }).kind).toBe("viewer");
    expect(citationTarget({ source_type: "pr", url: "http://github.com/o/r/pull/1" }).kind).toBe("viewer");
    expect(citationTarget({ source_type: "pr", url: null }).kind).toBe("viewer");
  });
  test("chip labels", () => {
    expect(citationChipLabel({ ...base, source_type: "pr", url: "https://github.com/o/r/pull/9" })).toBe("o/r PR #9");
    expect(citationChipLabel({ ...base, source_type: "issue", url: "https://github.com/o/r/issues/4" })).toBe("o/r Issue #4");
    expect(citationChipLabel(base)).toBe("a.py@abcdef1:1-2");
  });
});

describe("sourceTypesFor", () => {
  test("default omits, toggle includes all four", () => {
    expect(sourceTypesFor(false)).toBeUndefined();
    expect(sourceTypesFor(true)).toEqual(["code", "doc", "issue", "pr"]);
  });
});
