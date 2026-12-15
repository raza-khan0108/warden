import { afterEach, describe, expect, test, vi } from "vitest";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { Pill, type PillVariant } from "../components/Pill";
import { SegmentedControl } from "../components/SegmentedControl";
import { EmptyRow } from "../components/EmptyRow";
import { AvatarChip } from "../components/AvatarChip";
import { ListRow } from "../components/ListRow";
import { Button, ButtonLink } from "../components/Button";

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

describe("Pill", () => {
  const variants: PillVariant[] = ["pending", "active", "owner", "member", "failed"];
  test.each(variants)("renders %s label and data-variant", (v) => {
    render(<Pill variant={v}>{`label-${v}`}</Pill>);
    const el = screen.getByText(`label-${v}`);
    expect(el.getAttribute("data-variant")).toBe(v);
  });

  test("defaults label to the variant name", () => {
    render(<Pill variant="pending" />);
    expect(screen.getByText("pending")).toBeTruthy();
  });
});

describe("SegmentedControl", () => {
  const options = [
    { value: "code", label: "Code" },
    { value: "diagram", label: "Diagram" },
    { value: "chat", label: "Chat" },
  ];

  test("renders tabs with aria-selected on the active one", () => {
    render(<SegmentedControl options={options} value="diagram" onChange={() => {}} label="View" />);
    const tabs = screen.getAllByRole("tab");
    expect(tabs).toHaveLength(3);
    expect(screen.getByRole("tab", { name: "Diagram" }).getAttribute("aria-selected")).toBe("true");
    expect(screen.getByRole("tab", { name: "Code" }).getAttribute("aria-selected")).toBe("false");
  });

  test("tone=dark renders the dark pill wrapper, light the cream one", () => {
    const { rerender } = render(<SegmentedControl tone="dark" options={options} value="code" onChange={() => {}} />);
    expect(screen.getByRole("tablist").className).toContain("bg-bg-dark");
    expect(screen.getByRole("tab", { name: "Code" }).className).toContain("bg-accent");
    rerender(<SegmentedControl tone="light" options={options} value="code" onChange={() => {}} />);
    expect(screen.getByRole("tablist").className).toContain("bg-bg-cream");
  });

  test("onChange fires with clicked option value", () => {
    const onChange = vi.fn();
    render(<SegmentedControl options={options} value="code" onChange={onChange} />);
    fireEvent.click(screen.getByRole("tab", { name: "Chat" }));
    expect(onChange).toHaveBeenCalledTimes(1);
    expect(onChange).toHaveBeenCalledWith("chat");
  });
});

test("EmptyRow renders its label", () => {
  render(<EmptyRow label="Nothing here" />);
  expect(screen.getByText("Nothing here")).toBeTruthy();
});

describe("AvatarChip", () => {
  test("has aria-label and initials", () => {
    render(<AvatarChip name="Ada Lovelace" />);
    const el = screen.getByLabelText("Ada Lovelace");
    expect(el.textContent).toBe("AL");
  });

  test("single name gives single initial", () => {
    render(<AvatarChip name="warden" />);
    expect(screen.getByLabelText("warden").textContent).toBe("W");
  });
});

describe("ListRow", () => {
  test("shows title and trailing content", () => {
    render(<ListRow title="My Row" subtitle="sub" trailing={<span>trail</span>} />);
    expect(screen.getByText("My Row")).toBeTruthy();
    expect(screen.getByText("sub")).toBeTruthy();
    expect(screen.getByText("trail")).toBeTruthy();
  });

  test("omits trailing when not given", () => {
    render(<ListRow title="Solo" />);
    expect(screen.queryByText("trail")).toBeNull();
  });
});

describe("Button", () => {
  test("ButtonLink renders an anchor with href", () => {
    render(<ButtonLink href="http://x.test/go">Go</ButtonLink>);
    const a = screen.getByRole("link", { name: "Go" });
    expect(a.tagName).toBe("A");
    expect(a.getAttribute("href")).toBe("http://x.test/go");
  });

  test("Button renders a button and handles click", () => {
    const onClick = vi.fn();
    render(<Button onClick={onClick}>Press</Button>);
    fireEvent.click(screen.getByRole("button", { name: "Press" }));
    expect(onClick).toHaveBeenCalledTimes(1);
  });
});

import { DarkHeader } from "../components/DarkHeader";

test("DarkHeader shows a zero badge instead of a bare 0", () => {
  const { container } = render(<DarkHeader title="T" badge={0} />);
  const badge = container.querySelector("span");
  expect(badge?.textContent).toBe("0");
  expect(badge?.className).toContain("bg-accent");
});
