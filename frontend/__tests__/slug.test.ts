import { expect, test } from "vitest";
import { isValidSlug, slugify } from "../lib/slug";

test("slugify handles spaces", () => {
  expect(slugify("my cool org")).toBe("my-cool-org");
  expect(slugify("a   b")).toBe("a-b");
});
test("slugify lowercases", () => {
  expect(slugify("Acme CORP")).toBe("acme-corp");
});
test("slugify replaces symbols", () => {
  expect(slugify("Acme & Co.!")).toBe("acme-co");
  expect(slugify("a_b/c")).toBe("a-b-c");
});
test("slugify trims leading/trailing dashes", () => {
  expect(slugify("--acme--")).toBe("acme");
  expect(slugify("  !acme! ")).toBe("acme");
});
test("slugify empty", () => {
  expect(slugify("")).toBe("");
  expect(slugify("!!!")).toBe("");
});
test("isValidSlug accepts valid", () => {
  for (const s of ["a", "acme", "acme-corp", "a1-b2-c3", "123"]) {
    expect(isValidSlug(s)).toBe(true);
  }
});
test("isValidSlug rejects invalid", () => {
  for (const s of ["", "Acme", "-a", "a-", "a--b", "a b", "a_b", "a.b"]) {
    expect(isValidSlug(s)).toBe(false);
  }
});

import { isSubmittableSlug, slugRules } from "../lib/slug";

test("slugRules: empty satisfies nothing", () => {
  expect(slugRules("").every((r) => !r.met)).toBe(true);
});
test("slugRules: flags each violation", () => {
  const met = (s: string) => Object.fromEntries(slugRules(s).map((r) => [r.id, r.met]));
  expect(met("Acme").chars).toBe(false);
  expect(met("-a").edges).toBe(false);
  expect(met("a-").edges).toBe(false);
  expect(met("a--b").double).toBe(false);
  expect(met("a").length).toBe(false);
  expect(met("a".repeat(51)).length).toBe(false);
  expect(Object.values(met("acme-corp")).every(Boolean)).toBe(true);
});
test("isSubmittableSlug enforces backend length bounds", () => {
  expect(isSubmittableSlug("a")).toBe(false);
  expect(isSubmittableSlug("ab")).toBe(true);
  expect(isSubmittableSlug("a".repeat(50))).toBe(true);
  expect(isSubmittableSlug("a".repeat(51))).toBe(false);
  expect(isSubmittableSlug("a--b")).toBe(false);
});
