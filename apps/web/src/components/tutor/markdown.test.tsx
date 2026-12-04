import { render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, test, vi } from "vitest";

const mermaid = vi.hoisted(() => ({ initialize: vi.fn(), render: vi.fn() }));
vi.mock("mermaid", () => ({ default: mermaid }));

import { Markdown, safeUrl } from "@/components/tutor/markdown";

beforeEach(() => {
  vi.clearAllMocks();
});

describe("math", () => {
  test("renders inline and display math as MathML", () => {
    const source = ["Inline $x^2$ and", "", "$$", String.raw`\frac{a}{b}`, "$$"].join("\n");
    const { container } = render(<Markdown source={source} />);
    expect(container.querySelectorAll("math")).toHaveLength(2);
    expect(container.querySelector("math[display='block']")).not.toBeNull();
  });

  test("invalid TeX shows its source with a note", () => {
    render(<Markdown source={"Broken $$\\frac{$$"} />);
    const failed = screen.getByTestId("render-error");
    expect(failed).toHaveTextContent("\\frac{");
    expect(failed).toHaveTextContent("Couldn't render");
  });
});

describe("diagrams", () => {
  const diagram = "```mermaid\ngraph TD; A-->B\n```";

  test("draws the diagram and keeps a text version", async () => {
    mermaid.render.mockResolvedValue({ svg: "<svg data-testid='drawn'></svg>" });
    render(<Markdown source={diagram} />);
    expect(await screen.findByTestId("drawn")).toBeInTheDocument();
    expect(mermaid.initialize).toHaveBeenCalledWith(expect.objectContaining({ securityLevel: "strict" }));
    expect(screen.getByText("Text version of this diagram")).toBeInTheDocument();
    expect(screen.getByText("graph TD; A-->B")).toBeInTheDocument();
  });

  test("a diagram that fails shows its source with a note", async () => {
    mermaid.render.mockRejectedValue(new Error("parse"));
    render(<Markdown source={diagram} />);
    const failed = await screen.findByTestId("render-error");
    expect(failed).toHaveTextContent("graph TD; A-->B");
    expect(failed).toHaveTextContent("Couldn't render");
  });

  test("a diagram is drawn only once the message is whole", () => {
    render(<Markdown source={diagram} streaming />);
    expect(mermaid.render).not.toHaveBeenCalled();
    expect(screen.getByText("graph TD; A-->B")).toBeInTheDocument();
  });
});

describe("code", () => {
  test("colours a known language with Shiki", async () => {
    const { container } = render(<Markdown source={"```python\nprint('hi')\n```"} />);
    await waitFor(() => expect(container.querySelector("pre.shiki")).not.toBeNull());
    expect(container).toHaveTextContent("print('hi')");
  });

  test("an unknown language stays plain text", () => {
    render(<Markdown source={"```brainfuck\n+++\n```"} />);
    expect(screen.getByTestId("code-block")).toHaveTextContent("+++");
    expect(screen.queryByTestId("render-error")).toBeNull();
  });
});

describe("sanitising", () => {
  test("raw HTML is not rendered or run", () => {
    const { container } = render(
      <Markdown source={'Hi <script>window.hacked = true</script><img src=x onerror="window.hacked = true"><b>bold</b>'} />,
    );
    expect(container.querySelector("script, img, b")).toBeNull();
    expect((window as unknown as { hacked?: boolean }).hacked).toBeUndefined();
  });

  test("links keep http, https and mail only", () => {
    expect(safeUrl("https://example.com/a")).toBe("https://example.com/a");
    expect(safeUrl("mailto:a@b.c")).toBe("mailto:a@b.c");
    expect(safeUrl("javascript:alert(1)")).toBe("");
    expect(safeUrl(" data:text/html,x")).toBe("");
    const { container } = render(<Markdown source={"[x](javascript:alert(1)) [ok](https://example.com)"} />);
    const links = [...container.querySelectorAll("a")];
    expect(links.map((a) => a.getAttribute("href"))).toEqual(["", "https://example.com"].map((h) => h || null).map((h) => h ?? ""));
    expect(links[1]).toHaveAttribute("rel", "noopener noreferrer");
  });

  test("an image is never fetched: its alt text stands in", () => {
    const { container } = render(<Markdown source={"![a chart](https://example.com/c.png)"} />);
    expect(container.querySelector("img")).toBeNull();
    expect(container).toHaveTextContent("a chart");
  });
});
