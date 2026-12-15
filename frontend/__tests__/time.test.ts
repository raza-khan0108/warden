import { describe, expect, test } from "vitest";
import {
  formatDuration,
  jobKindDescription,
  jobKindLabel,
  relativeTime,
  shortRepoName,
  splitRepoName,
} from "../lib/time";

const now = new Date("2026-01-01T12:00:00Z").getTime();
const ago = (s: number) => new Date(now - s * 1000).toISOString();

describe("relativeTime", () => {
  test("buckets", () => {
    expect(relativeTime(ago(5), now)).toBe("just now");
    expect(relativeTime(ago(120), now)).toBe("2 min ago");
    expect(relativeTime(ago(3 * 3600), now)).toBe("3 h ago");
    expect(relativeTime(ago(5 * 86400), now)).toBe("5 d ago");
  });
  test("future clamps, null and garbage handled", () => {
    expect(relativeTime(ago(-30), now)).toBe("just now");
    expect(relativeTime(null, now)).toBe("-");
    expect(relativeTime("nope", now)).toBe("nope");
  });
});

describe("formatDuration", () => {
  test("formats", () => {
    expect(formatDuration("2026-01-01T00:00:00Z", "2026-01-01T00:01:11Z")).toBe("71 s");
    expect(formatDuration("2026-01-01T00:00:00Z", "2026-01-01T00:05:05Z")).toBe("5 min 5 s");
    expect(formatDuration("2026-01-01T00:00:00Z", "2026-01-01T00:05:00Z")).toBe("5 min");
    expect(formatDuration("2026-01-01T00:00:00Z", "2026-01-01T01:04:00Z")).toBe("1 h 4 min");
  });
  test("null when not computable", () => {
    expect(formatDuration(null, "2026-01-01T00:00:00Z")).toBeNull();
    expect(formatDuration("2026-01-01T00:00:10Z", "2026-01-01T00:00:00Z")).toBeNull();
    expect(formatDuration("x", "y")).toBeNull();
  });
});

describe("labels", () => {
  test("job kinds", () => {
    expect(jobKindLabel("full")).toBe("Full index");
    expect(jobKindLabel("issues")).toBe("Issues & PRs");
    expect(jobKindLabel("incremental")).toBe("Incremental update");
    expect(jobKindLabel("weird")).toBe("weird");
    expect(jobKindDescription("full")).not.toBe("");
    expect(jobKindDescription("weird")).toBe("");
  });
  test("repo names", () => {
    expect(shortRepoName("acme/api")).toBe("api");
    expect(splitRepoName("acme/api")).toEqual({ owner: "acme", name: "api" });
    expect(splitRepoName("solo")).toEqual({ owner: "", name: "solo" });
  });
});
