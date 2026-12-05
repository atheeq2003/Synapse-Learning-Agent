"use client";

import { Children, type ComponentProps, type ReactElement, type ReactNode, isValidElement, useMemo } from "react";
import ReactMarkdown, { type Components } from "react-markdown";
import remarkGfm from "remark-gfm";
import remarkMath from "remark-math";

import { CodeBlock } from "@/components/tutor/code-block";
import { MermaidBlock } from "@/components/tutor/mermaid-block";
import { RenderError } from "@/components/tutor/render-error";
import { mathml } from "@/lib/tutor/math";

const SAFE_LINK = /^(https?:|mailto:)/i;

/** Links to http, https and mail only; anything else (javascript:, data:) is dropped. */
export function safeUrl(url: string): string {
  return SAFE_LINK.test(url.trim()) ? url : "";
}

function Math({ source, display }: { source: string; display: boolean }) {
  let html: string;
  try {
    html = mathml(source, display);
  } catch {
    return <RenderError source={source} block={display} />;
  }
  const Tag = display ? "div" : "span";
  // KaTeX's MathML output escapes the TeX; `trust` is off.
  return <Tag className={display ? "my-3 overflow-x-auto" : undefined} dangerouslySetInnerHTML={{ __html: html }} />;
}

function textOf(node: unknown): string {
  return Children.toArray(node as never)
    .map((child) => (typeof child === "string" ? child : ""))
    .join("");
}

// The tutor marks an analogy as a fenced block whose info string is `analogy:<id>`.
const ANALOGY_FENCE = /(?:^|\s)language-analogy:([a-z0-9][a-z0-9-]{0,23})(?:\s|$)/;

/** Draws the controls of one analogy; the first block of an id gets them, a repeat does not. */
export type AnalogyControls = (blockId: string) => ReactNode;

const ANALOGY_OPEN = /^(?:`{3,}|~{3,})analogy:([a-z0-9][a-z0-9-]{0,23})[ 	]*$/gm;

/** Where the first block of each analogy id starts, so a repeated id gets no second set of controls. */
const NONE: Set<number> = new Set();

// The API only knows the first MAX_ANALOGIES blocks, each at most MAX_ANALOGY_CHARS long; a block
// beyond that is drawn but cannot be rated, so it gets no controls.
const MAX_ANALOGIES = 12;
const MAX_ANALOGY_CHARS = 3000;

function firstOffsets(source: string): Set<number> {
  const seen = new Set<string>();
  const offsets = new Set<number>();
  for (const found of [...source.matchAll(ANALOGY_OPEN)].slice(0, MAX_ANALOGIES)) {
    if (seen.has(found[1] ?? "")) continue;
    seen.add(found[1] ?? "");
    offsets.add(found.index);
  }
  return offsets;
}

function components(streaming: boolean, controls: AnalogyControls | undefined, firsts: Set<number>): Components {
  return {
  // remark-math turns `$x$` and `$$x$$` into code elements marked `language-math`.
  code({ className, children }) {
    const classes = className ?? "";
    if (classes.includes("language-math")) {
      return <Math source={textOf(children)} display={classes.includes("math-display")} />;
    }
    return <code className="rounded bg-muted px-1 py-0.5 text-[0.9em]">{children}</code>;
  },
  pre({ children, node }) {
    const child = Children.toArray(children)[0];
    if (!isValidElement(child)) return <pre>{children}</pre>;
    const props = (child as ReactElement<ComponentProps<"code">>).props;
    const classes = props.className ?? "";
    // A display-math block is a `pre` holding a math code element: it has no frame of its own.
    if (classes.includes("language-math")) return <>{child}</>;
    const analogy = ANALOGY_FENCE.exec(classes)?.[1];
    if (analogy !== undefined) {
      const offset = node?.position?.start.offset;
      const body = textOf(props.children).replace(/\n$/, "");
      const first =
        body.length <= MAX_ANALOGY_CHARS && (offset === undefined || firsts.has(offset));
      return (
        <figure
          data-testid="analogy-block"
          data-analogy={analogy}
          className="group/analogy my-3 space-y-2 rounded-md border border-border p-3"
        >
          <figcaption className="text-xs font-medium text-muted-foreground">Analogy</figcaption>
          <Markdown source={body} streaming={streaming} />
          {first && !streaming && controls?.(analogy)}
        </figure>
      );
    }
    const fence = /language-([\w+-]+)/.exec(classes)?.[1];
    const source = textOf(props.children).replace(/\n$/, "");
    if (fence === "mermaid" && streaming) {
      // The diagram is drawn once the message is whole: half a diagram would flash an error.
      return (
        <pre className="my-3 overflow-x-auto rounded-md border border-border bg-muted p-3 text-sm">
          <code>{source}</code>
        </pre>
      );
    }
    if (fence === "mermaid") return <MermaidBlock source={source} dark={document.documentElement.classList.contains("dark")} />;
    return <CodeBlock source={source} fence={fence} />;
  },
  a({ href, children }) {
    return (
      <a href={href} target="_blank" rel="noopener noreferrer" className="text-primary underline underline-offset-4">
        {children}
      </a>
    );
  },
  // No image is fetched from inside a message: the alt text stands in.
  img({ alt }) {
    return <span>{alt ?? ""}</span>;
  },
  table({ children }) {
    return (
      <div className="my-3 overflow-x-auto">
        <table className="w-full text-sm">{children}</table>
      </div>
    );
  },
  };
}

/** A tutor message as markdown. No raw HTML is rendered and nothing is fetched from a URL. */
export function Markdown({
  source,
  streaming = false,
  analogyControls,
}: {
  source: string;
  streaming?: boolean;
  analogyControls?: AnalogyControls;
}) {
  // While streaming no analogy has controls, so the map must not change with every new token.
  const firsts = useMemo(() => (streaming ? NONE : firstOffsets(source)), [streaming, source]);
  const map = useMemo(
    () => components(streaming, analogyControls, firsts),
    [streaming, analogyControls, firsts],
  );
  const plugins = useMemo(() => [remarkGfm, [remarkMath, { singleDollarTextMath: true }] as never], []);
  return (
    <div className="tutor-prose" data-testid="markdown">
      <ReactMarkdown remarkPlugins={plugins} components={map} skipHtml urlTransform={safeUrl}>
        {source}
      </ReactMarkdown>
    </div>
  );
}
