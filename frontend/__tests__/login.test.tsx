import { afterEach, describe, expect, test, vi } from "vitest";
import { cleanup, render, screen, waitFor } from "@testing-library/react";
import LoginPage from "../app/login/page";
import { API } from "../lib/api";

function providers(body: unknown, ok = true) {
  vi.stubGlobal("fetch", vi.fn().mockResolvedValue({ ok, status: ok ? 200 : 500, json: async () => body }));
}
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("LoginPage", () => {
  test("both providers enabled link to the API", async () => {
    providers({ github: true, google: true });
    render(<LoginPage searchParams={{}} />);
    expect(screen.getByRole("link", { name: "Continue with GitHub" }).getAttribute("href")).toBe(`${API}/auth/github/login`);
    expect(screen.getByRole("link", { name: "Continue with Google" }).getAttribute("href")).toBe(`${API}/auth/google/login`);
    expect(screen.getByText(/never writes to your repos without your approval/i)).toBeTruthy();
  });

  test("google disabled with tooltip when providers says false", async () => {
    providers({ github: true, google: false });
    render(<LoginPage searchParams={{}} />);
    await waitFor(() => expect(screen.queryByRole("link", { name: "Continue with Google" })).toBeNull());
    const btn = screen.getByRole("button", { name: /Continue with Google/ }) as HTMLButtonElement;
    expect(btn.disabled).toBe(true);
    expect(btn.title).toBeTruthy();
    expect(screen.getByRole("link", { name: "Continue with GitHub" })).toBeTruthy();
  });

  test("providers lookup failure leaves buttons usable", async () => {
    providers(null, false);
    render(<LoginPage searchParams={{}} />);
    expect(screen.getByRole("link", { name: "Continue with Google" })).toBeTruthy();
  });

  test("?error= renders an inline alert", () => {
    providers({ github: true, google: true });
    render(<LoginPage searchParams={{ error: "access_denied" }} />);
    expect(screen.getByRole("alert").textContent).toMatch(/cancelled or not allowed/i);
  });

  test("no error, no alert", () => {
    providers({ github: true, google: true });
    render(<LoginPage searchParams={{}} />);
    expect(screen.queryByRole("alert")).toBeNull();
  });
});
