import { describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen } from "@testing-library/react";
import { Markdown } from "../components/Markdown";

describe("Markdown", () => {
  it("renders inline code, bold and italic", () => {
    const { container } = render(<Markdown text={"Use `len(values)` and **bold** and *it*"} />);
    expect(container.querySelector("code")?.textContent).toBe("len(values)");
    expect(container.querySelector("strong")?.textContent).toBe("bold");
    expect(container.querySelector("em")?.textContent).toBe("it");
  });

  it("renders fenced code, including an unterminated one while streaming", () => {
    const { container, rerender } = render(<Markdown text={"Intro\n\n```python\nx = 1\n```\nAfter"} />);
    expect(container.querySelector("pre code")?.textContent).toBe("x = 1");
    expect(container.textContent).toContain("After");
    rerender(<Markdown text={"Intro\n```ts\nconst a = 1;"} />);
    expect(container.querySelector("pre code")?.textContent).toBe("const a = 1;");
  });

  it("renders bullet and numbered lists", () => {
    const { container } = render(<Markdown text={"- one\n- two\n\n1. first\n2. second"} />);
    expect(container.querySelectorAll("ul li")).toHaveLength(2);
    expect(container.querySelectorAll("ol li")).toHaveLength(2);
  });

  it("never injects HTML: tags stay text", () => {
    const { container } = render(<Markdown text={'<img src=x onerror="alert(1)"> <script>bad()</script>'} />);
    expect(container.querySelector("img")).toBeNull();
    expect(container.querySelector("script")).toBeNull();
    expect(container.textContent).toContain("<script>bad()</script>");
  });

  it("only links http(s); javascript: and other schemes stay text", () => {
    const { container } = render(
      <Markdown text={"[ok](https://example.com/a) [bad](javascript:alert(1)) [data](data:text/html,x)"} />,
    );
    const links = container.querySelectorAll("a");
    expect(links).toHaveLength(1);
    expect(links[0].getAttribute("href")).toBe("https://example.com/a");
    expect(links[0].getAttribute("rel")).toContain("noopener");
    expect(container.textContent).toContain("javascript:alert(1)");
  });

  it("keeps citation markers clickable inside normal text and inside lists", () => {
    const cit = { path: "app/a.py", sha: "0123456789abcdef", start_line: 1, end_line: 4 } as never;
    const onOpen = vi.fn();
    render(
      <Markdown
        text={"- see [app/a.py@0123456:1-4] for `x`"}
        citations={[cit]}
        onOpenCitation={onOpen}
      />,
    );
    fireEvent.click(screen.getByRole("button", { name: "[app/a.py@0123456:1-4]" }));
    expect(onOpen).toHaveBeenCalledOnce();
  });

  it("does not turn snake_case or math stars into emphasis", () => {
    const { container } = render(<Markdown text={"call get_user_by_id and 2 * 3 * 4"} />);
    expect(container.querySelector("em")).toBeNull();
    expect(container.textContent).toBe("call get_user_by_id and 2 * 3 * 4");
  });

  it("handles empty text without crashing", () => {
    const { container } = render(<Markdown text="" />);
    expect(container.textContent).toBe("");
  });
});

describe("Markdown lists with code (LLM answer shape)", () => {
  const text = [
    "1. **Receive** the request.",
    "   ```python",
    "   body = await request.body()",
    "   ```",
    "",
    "2. **Verify** the signature.",
    "   * header `X-Hub-Signature-256`",
    "   ```python",
    "   if bad:",
    "       raise HTTPException(401)",
    "   ```",
    "",
    "3. Done.",
  ].join("\n");

  it("keeps one numbered list across blank lines and renders indented fences as code", () => {
    const { container } = render(<Markdown text={text} />);
    const ols = container.querySelectorAll("ol");
    expect(ols).toHaveLength(1);
    expect(ols[0].querySelectorAll(":scope > li")).toHaveLength(3);
    const codes = container.querySelectorAll("pre > code");
    expect(container.querySelectorAll("pre")).toHaveLength(2);
    expect(codes).toHaveLength(2);
    expect(codes[0].textContent).toBe("body = await request.body()");
    expect(codes[1].textContent).toBe("if bad:\n    raise HTTPException(401)");
    expect(container.textContent).not.toContain("```");
  });

  it("honours a list's starting number", () => {
    const { container } = render(<Markdown text={"3. three\n4. four"} />);
    expect(container.querySelector("ol")?.getAttribute("start")).toBe("3");
  });
});

describe("Markdown rules and edge cases", () => {
  it("renders --- between blocks as a rule, not text, and keeps list dashes as bullets", () => {
    const { container } = render(<Markdown text={"Intro\n\n---\n\n- item"} />);
    expect(container.querySelectorAll("hr")).toHaveLength(1);
    expect(container.textContent).not.toContain("---");
    expect(container.querySelectorAll("ul li")).toHaveLength(1);
  });
});
