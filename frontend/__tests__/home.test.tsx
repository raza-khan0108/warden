import { render, screen } from "@testing-library/react";
import { expect, test } from "vitest";
import Home from "../app/page";

test("home renders login link", () => {
  render(<Home />);
  const link = screen.getByRole("link", { name: /sign in with github/i });
  expect(link.getAttribute("href")).toBe("http://localhost:8000/auth/github/login");
});
