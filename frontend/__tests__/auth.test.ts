import { afterEach, describe, expect, test, vi } from "vitest";
import { SESSION_COOKIE, shouldRedirectToLogin } from "../lib/auth";
import { apiFetch } from "../lib/api";

describe("shouldRedirectToLogin", () => {
  test("cookie name matches backend", () => expect(SESSION_COOKIE).toBe("warden_session"));
  test("redirects /orgs paths without a cookie", () => {
    for (const p of ["/orgs", "/orgs/1", "/orgs/1/repos/2/diagram"]) expect(shouldRedirectToLogin(p, false)).toBe(true);
  });
  test("protects /home paths without a cookie", () => {
    for (const p of ["/home", "/home/x"]) expect(shouldRedirectToLogin(p, false)).toBe(true);
    expect(shouldRedirectToLogin("/home", true)).toBe(false);
    expect(shouldRedirectToLogin("/homepage", false)).toBe(false);
    expect(shouldRedirectToLogin("/login", false)).toBe(false);
  });
  test("lets through when cookie present", () => expect(shouldRedirectToLogin("/orgs/1", true)).toBe(false));
  test("ignores public and lookalike paths", () => {
    for (const p of ["/", "/orgsfoo", "/about"]) expect(shouldRedirectToLogin(p, false)).toBe(false);
  });
});

describe("apiFetch 401 handling", () => {
  afterEach(() => vi.unstubAllGlobals());
  test("401 sends the user to /", async () => {
    const assign = vi.fn();
    vi.stubGlobal("fetch", vi.fn(async () => ({ status: 401, ok: false })));
    vi.spyOn(window, "location", "get").mockReturnValue({ assign } as unknown as Location);
    await apiFetch("http://x/orgs");
    expect(assign).toHaveBeenCalledWith("/");
  });
  test("200 does not redirect", async () => {
    const assign = vi.fn();
    vi.stubGlobal("fetch", vi.fn(async () => ({ status: 200, ok: true })));
    vi.spyOn(window, "location", "get").mockReturnValue({ assign } as unknown as Location);
    await apiFetch("http://x/orgs");
    expect(assign).not.toHaveBeenCalled();
  });
});
