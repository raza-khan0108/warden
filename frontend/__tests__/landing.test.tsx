import { afterEach, beforeEach, describe, expect, test, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import Landing from "../app/page";
import { LandingHero } from "../components/LandingHero";

beforeEach(() => sessionStorage.clear());
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

function workspace(ok: boolean) {
  vi.stubGlobal("fetch", vi.fn().mockResolvedValue({ ok, status: ok ? 200 : 401, json: async () => ({ org_id: "o1" }) }));
}
const paste = (v: string) => {
  fireEvent.change(screen.getByLabelText("Paste a GitHub repo link"), { target: { value: v } });
  fireEvent.submit(screen.getByLabelText("Paste a GitHub repo link").closest("form")!);
};

describe("Landing", () => {
  test("renders features and how it works", () => {
    workspace(false);
    render(<Landing />);
    for (const t of ["Ask with citations", "Architecture diagram", "PR review", "How it works"]) {
      expect(screen.getByRole("heading", { name: t })).toBeTruthy();
    }
  });

  test("signed-out paste stores URL and goes to /login", async () => {
    workspace(false);
    const navigate = vi.fn();
    render(<LandingHero navigate={navigate} />);
    await waitFor(() => expect(screen.getByText(/already have an account/i)).toBeTruthy());
    paste("pallets/click");
    expect(sessionStorage.getItem("warden.pendingRepoUrl")).toBe("https://github.com/pallets/click");
    expect(navigate).toHaveBeenCalledWith("/login");
  });

  test("invalid paste shows inline error and does not navigate", () => {
    workspace(false);
    const navigate = vi.fn();
    render(<LandingHero navigate={navigate} />);
    paste("https://evil.com/a/b");
    expect(screen.getByRole("alert").textContent).toMatch(/github\.com/);
    expect(navigate).not.toHaveBeenCalled();
    expect(sessionStorage.getItem("warden.pendingRepoUrl")).toBeNull();
  });

  test("signed-in visitor gets Go to your repos and /home", async () => {
    workspace(true);
    const navigate = vi.fn();
    render(<LandingHero navigate={navigate} />);
    const link = await screen.findByRole("link", { name: "Go to your repos" });
    expect(link.getAttribute("href")).toBe("/home");
    paste("pallets/click");
    expect(navigate).toHaveBeenCalledWith("/home");
  });
});
