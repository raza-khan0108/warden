import { afterEach, beforeEach, describe, expect, test, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import OrgsPage from "../app/orgs/page";
import { API } from "../lib/api";

function mockFetch(res: { ok: boolean; status?: number; body?: unknown }) {
  const fn = vi.fn().mockResolvedValue({
    ok: res.ok,
    status: res.status ?? (res.ok ? 200 : 500),
    json: async () => res.body,
  });
  vi.stubGlobal("fetch", fn);
  return fn;
}

beforeEach(() => {
  vi.restoreAllMocks();
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("OrgsPage", () => {
  test("empty list shows EmptyRow", async () => {
    const f = mockFetch({ ok: true, body: [] });
    render(<OrgsPage />);
    expect(await screen.findByText("No organizations yet")).toBeTruthy();
    expect(f).toHaveBeenCalledWith(`${API}/orgs`, expect.objectContaining({ credentials: "include" }));
  });

  test("owner org shows name, owner pill and install link", async () => {
    mockFetch({ ok: true, body: [{ id: "abc", name: "Acme", role: "owner" }] });
    render(<OrgsPage />);
    expect(await screen.findByText("Acme")).toBeTruthy();
    expect(document.querySelector('[data-variant="owner"]')).not.toBeNull();
    const link = screen.getByRole("link", { name: "Install GitHub App" });
    expect(link.getAttribute("href")).toBe(`${API}/orgs/abc/github/install`);
  });

  test("member org has no install link", async () => {
    mockFetch({ ok: true, body: [{ id: 2, name: "Beta", role: "member" }] });
    render(<OrgsPage />);
    expect(await screen.findByText("Beta")).toBeTruthy();
    expect(document.querySelector('[data-variant="member"]')).not.toBeNull();
    expect(screen.queryByRole("link", { name: /install github app/i })).toBeNull();
  });

  test("non-ok response shows error and does not crash", async () => {
    mockFetch({ ok: false, status: 500 });
    render(<OrgsPage />);
    await waitFor(() => expect(screen.getByText(/could not load organizations/i)).toBeTruthy());
    expect(screen.getByText(/500/)).toBeTruthy();
    expect(screen.queryByText("No organizations yet")).toBeNull();
  });

  test("401 shows friendly signed-out state without the create form", async () => {
    mockFetch({ ok: false, status: 401 });
    render(<OrgsPage />);
    expect(await screen.findByText("Sign in to see your organizations.")).toBeTruthy();
    const link = screen.getByRole("link", { name: /sign in with github/i });
    expect(link.getAttribute("href")).toBe(`${API}/auth/github/login`);
    expect(screen.queryByText(/401/)).toBeNull();
    expect(screen.queryByText("Create organization")).toBeNull();
  });

  test("401 signed-out state has no New organization button", async () => {
    mockFetch({ ok: false, status: 401 });
    render(<OrgsPage />);
    await screen.findByText("Sign in to see your organizations.");
    expect(screen.queryByRole("button", { name: /new organization/i })).toBeNull();
  });

  test("grid renders multiple orgs with count heading", async () => {
    mockFetch({
      ok: true,
      body: [
        { id: "1", name: "Acme", role: "owner" },
        { id: "2", name: "Beta", role: "member" },
        { id: "3", name: "Gamma", role: "owner" },
      ],
    });
    render(<OrgsPage />);
    await screen.findByText("Gamma");
    expect(screen.getAllByRole("listitem")).toHaveLength(3);
    expect(screen.getByRole("heading", { name: "Organizations" })).toBeTruthy();
    expect(screen.getAllByRole("link", { name: "Install GitHub App" })).toHaveLength(2);
  });
});

describe("Create organization dialog", () => {
  function setup(orgs: unknown[], ...next: unknown[]) {
    const f = vi.fn().mockResolvedValueOnce({ ok: true, status: 200, json: async () => orgs });
    for (const n of next) f.mockResolvedValueOnce(n);
    vi.stubGlobal("fetch", f);
    render(<OrgsPage />);
    return f;
  }
  const res = (status: number, body?: unknown) => ({ ok: status < 400, status, json: async () => body });

  async function openFromHeader() {
    const trigger = (await screen.findAllByRole("button", { name: /new organization/i }))[0];
    trigger.focus();
    fireEvent.click(trigger);
    return trigger;
  }

  const nameInput = () => screen.getByLabelText("Name") as HTMLInputElement;
  const slugInput = () => screen.getByLabelText("Slug") as HTMLInputElement;
  const submit = () => screen.getByRole("button", { name: "Create organization" }) as HTMLButtonElement;
  const chip = (id: string) => document.querySelector(`[data-rule="${id}"]`) as HTMLElement;

  test("opens from the header button as an accessible modal with focus on Name", async () => {
    setup([{ id: "a", name: "Acme", role: "owner" }]);
    await openFromHeader();
    const dlg = screen.getByRole("dialog");
    expect(dlg.getAttribute("aria-modal")).toBe("true");
    const labelId = dlg.getAttribute("aria-labelledby")!;
    expect(document.getElementById(labelId)?.textContent).toMatch(/create an organization/i);
    expect(document.activeElement).toBe(nameInput());
    expect(document.body.style.overflow).toBe("hidden");
  });

  test("opens from the empty-state button", async () => {
    setup([]);
    fireEvent.click(await screen.findByRole("button", { name: "Create your first organization" }));
    expect(screen.getByRole("dialog")).toBeTruthy();
  });

  test("Escape closes, focus returns to trigger, scroll lock released", async () => {
    setup([{ id: "a", name: "Acme", role: "owner" }]);
    const trigger = await openFromHeader();
    fireEvent.keyDown(document, { key: "Escape" });
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(document.activeElement).toBe(trigger);
    expect(document.body.style.overflow).not.toBe("hidden");
  });

  test("backdrop click and Cancel close", async () => {
    setup([{ id: "a", name: "Acme", role: "owner" }]);
    await openFromHeader();
    fireEvent.click(screen.getByTestId("dialog-backdrop"));
    expect(screen.queryByRole("dialog")).toBeNull();
    await openFromHeader();
    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  test("Tab wraps within the dialog (focus trap)", async () => {
    setup([{ id: "a", name: "Acme", role: "owner" }]);
    await openFromHeader();
    screen.getByRole("button", { name: "Cancel" }).focus();
    // Submit is disabled, so Cancel is the last focusable element.
    fireEvent.keyDown(document, { key: "Tab" });
    expect(document.activeElement).toBe(nameInput());
    fireEvent.keyDown(document, { key: "Tab", shiftKey: true });
    expect(document.activeElement).toBe(screen.getByRole("button", { name: "Cancel" }));
  });

  test("slug follows name until edited; Reset to auto re-syncs", async () => {
    setup([]);
    fireEvent.click(await screen.findByRole("button", { name: "Create your first organization" }));
    expect(screen.queryByRole("button", { name: "Reset to auto" })).toBeNull();
    fireEvent.change(nameInput(), { target: { value: "New Co" } });
    expect(slugInput().value).toBe("new-co");
    expect(screen.getByTestId("identifier").textContent).toContain("@new-co");
    fireEvent.change(slugInput(), { target: { value: "custom" } });
    fireEvent.change(nameInput(), { target: { value: "New Company" } });
    expect(slugInput().value).toBe("custom");
    fireEvent.click(screen.getByRole("button", { name: "Reset to auto" }));
    expect(slugInput().value).toBe("new-company");
    expect(screen.queryByRole("button", { name: "Reset to auto" })).toBeNull();
    fireEvent.change(nameInput(), { target: { value: "Other" } });
    expect(slugInput().value).toBe("other");
  });

  test("checklist chips reflect rule state and submit gating", async () => {
    setup([]);
    fireEvent.click(await screen.findByRole("button", { name: "Create your first organization" }));
    expect(submit().disabled).toBe(true);
    fireEvent.change(nameInput(), { target: { value: "Acme" } });
    expect(submit().disabled).toBe(false);
    for (const id of ["chars", "edges", "double", "length"]) expect(chip(id).dataset.met).toBe("true");
    expect(chip("chars").className).toContain("bg-chip-green");

    fireEvent.change(slugInput(), { target: { value: "a--b" } });
    expect(chip("double").dataset.met).toBe("false");
    expect(chip("double").className).not.toContain("bg-chip-green");
    expect(chip("chars").dataset.met).toBe("true");
    expect(submit().disabled).toBe(true);

    fireEvent.change(slugInput(), { target: { value: "-ab" } });
    expect(chip("edges").dataset.met).toBe("false");
    fireEvent.change(slugInput(), { target: { value: "Ab" } });
    expect(chip("chars").dataset.met).toBe("false");
    fireEvent.change(slugInput(), { target: { value: "a" } });
    expect(chip("length").dataset.met).toBe("false");
    expect(submit().disabled).toBe(true);

    fireEvent.change(nameInput(), { target: { value: "   " } });
    fireEvent.change(slugInput(), { target: { value: "ok" } });
    expect(submit().disabled).toBe(true);
  });

  test("409 shows slug-taken inline and focuses the slug field", async () => {
    const f = setup([], res(409));
    fireEvent.click(await screen.findByRole("button", { name: "Create your first organization" }));
    fireEvent.change(nameInput(), { target: { value: "Acme" } });
    fireEvent.click(submit());
    expect(await screen.findByText("That slug is taken")).toBeTruthy();
    expect(document.activeElement).toBe(slugInput());
    expect(slugInput().getAttribute("aria-invalid")).toBe("true");
    expect(f).toHaveBeenCalledTimes(2);
  });

  test("401 shows a sign-in link", async () => {
    setup([], res(401));
    fireEvent.click(await screen.findByRole("button", { name: "Create your first organization" }));
    fireEvent.change(nameInput(), { target: { value: "Acme" } });
    fireEvent.click(submit());
    const link = await within(await screen.findByRole("alert")).findByRole("link", { name: "Sign in" });
    expect(link.getAttribute("href")).toBe(`${API}/auth/github/login`);
  });

  test("422 and network errors show generic messages", async () => {
    const f = setup([], res(422));
    fireEvent.click(await screen.findByRole("button", { name: "Create your first organization" }));
    fireEvent.change(nameInput(), { target: { value: "Acme" } });
    fireEvent.click(submit());
    expect(await screen.findByText("Please check the name and slug and try again.")).toBeTruthy();
    f.mockRejectedValueOnce(new Error("down"));
    fireEvent.click(submit());
    expect(await screen.findByText("Could not reach the server.")).toBeTruthy();
  });

  test("success: POSTs trimmed name + slug, shows install step, org joins the list", async () => {
    const f = setup([], res(201, { id: "n1", name: "New Co", role: "owner" }));
    fireEvent.click(await screen.findByRole("button", { name: "Create your first organization" }));
    fireEvent.change(nameInput(), { target: { value: "  New Co " } });
    fireEvent.click(submit());
    expect(await screen.findByText("New Co is ready")).toBeTruthy();
    expect(f).toHaveBeenLastCalledWith(
      `${API}/orgs`,
      expect.objectContaining({
        method: "POST",
        credentials: "include",
        body: JSON.stringify({ name: "New Co", slug: "new-co" }),
      }),
    );
    const dlg = screen.getByRole("dialog");
    const install = within(dlg).getByRole("link", { name: "Install GitHub App" });
    expect(install.getAttribute("href")).toBe(`${API}/orgs/n1/github/install`);
    // New org is already in the grid behind the dialog, highlighted.
    const item = screen.getAllByRole("listitem")[0];
    expect(within(item).getByText("New Co")).toBeTruthy();
    expect(item.querySelector('[data-highlight="true"]')).not.toBeNull();
    fireEvent.click(within(dlg).getByRole("button", { name: "Do it later" }));
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(screen.getByText("New Co")).toBeTruthy();
  });

  test("highlight clears after ~2s", async () => {
    setup([], res(201, { id: "n1", name: "New Co", role: "owner" }));
    fireEvent.click(await screen.findByRole("button", { name: "Create your first organization" }));
    fireEvent.change(nameInput(), { target: { value: "New Co" } });
    fireEvent.click(submit());
    await screen.findByText("New Co is ready");
    expect(document.querySelector('[data-highlight="true"]')).not.toBeNull();
    await waitFor(() => expect(document.querySelector('[data-highlight="true"]')).toBeNull(), {
      timeout: 3500,
    });
  }, 8000);

  test("dialog state resets when reopened", async () => {
    setup([{ id: "a", name: "Acme", role: "owner" }]);
    await openFromHeader();
    fireEvent.change(nameInput(), { target: { value: "Draft" } });
    fireEvent.keyDown(document, { key: "Escape" });
    await openFromHeader();
    expect(nameInput().value).toBe("");
    expect(slugInput().value).toBe("");
  });
});
