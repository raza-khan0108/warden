import { describe, expect, test } from "vitest";
import { parseRepoUrl } from "../lib/repoUrl";

describe("parseRepoUrl", () => {
  test.each([
    ["https://github.com/pallets/click", "pallets/click"],
    ["  https://github.com/pallets/click  ", "pallets/click"],
    ["pallets/click", "pallets/click"],
    ["https://github.com/pallets/click.git", "pallets/click"],
    ["https://www.github.com/pallets/click/", "pallets/click"],
    ["https://github.com/pallets/click/tree/main/src", "pallets/click"],
    ["github.com/pallets/click", "pallets/click"],
    ["https://github.com/a/b.c_d-e", "a/b.c_d-e"],
  ])("accepts %s", (input, full) => {
    const r = parseRepoUrl(input);
    expect(r.ok).toBe(true);
    if (r.ok) {
      expect(r.fullName).toBe(full);
      expect(r.url).toBe(`https://github.com/${full}`);
    }
  });

  test.each([
    "",
    "   ",
    "pallets",
    "http://github.com/a/b",
    "file:///etc/passwd",
    "https://evil.com/github.com/a/b",
    "https://github.com.evil.com/a/b",
    "https://user@github.com/a/b",
    "https://github.com:8080/a/b",
    "https://github.com/a",
    "https://github.com/a/b/issues",
    "a/b/c",
    "a b/c",
    "-bad-/name",
    "a/..",
    "git@github.com:a/b.git",
  ])("rejects %j", (input) => {
    const r = parseRepoUrl(input);
    expect(r.ok).toBe(false);
    if (!r.ok) expect(r.error.length).toBeGreaterThan(0);
  });
});
