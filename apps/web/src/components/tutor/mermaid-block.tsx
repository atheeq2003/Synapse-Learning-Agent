"use client";

import { useEffect, useId, useState } from "react";

import { RenderError } from "@/components/tutor/render-error";

type Rendered = { kind: "pending" } | { kind: "svg"; svg: string } | { kind: "failed" };

/** A Mermaid diagram in a bordered figure, with its source as the text version. */
export function MermaidBlock({ source, dark }: { source: string; dark: boolean }) {
  const id = `mermaid-${useId().replace(/:/g, "")}`;
  const [result, setResult] = useState<Rendered>({ kind: "pending" });

  useEffect(() => {
    let cancelled = false;
    void (async () => {
      try {
        const { default: mermaid } = await import("mermaid");
        // "strict" encodes the diagram's text and turns click handlers and scripts off.
        mermaid.initialize({ startOnLoad: false, securityLevel: "strict", theme: dark ? "dark" : "default" });
        const { svg } = await mermaid.render(id, source);
        if (!cancelled) setResult({ kind: "svg", svg });
      } catch {
        if (!cancelled) setResult({ kind: "failed" });
      }
    })();
    return () => {
      cancelled = true;
      document.getElementById(id)?.remove();
    };
  }, [source, id, dark]);

  if (result.kind === "failed") return <RenderError source={source} />;
  return (
    <figure className="my-3 rounded-lg border border-border p-3" data-testid="mermaid-figure">
      {result.kind === "svg" ? (
        <div
          role="img"
          aria-label="Diagram. A text version follows."
          className="overflow-x-auto [&_svg]:mx-auto [&_svg]:h-auto [&_svg]:max-w-full"
          // Mermaid in strict mode returns sanitised SVG.
          dangerouslySetInnerHTML={{ __html: result.svg }}
        />
      ) : (
        <div aria-hidden className="h-24 animate-pulse rounded-md bg-muted" />
      )}
      <figcaption>
        <details className="mt-2 text-sm">
          <summary className="cursor-pointer text-muted-foreground">Text version of this diagram</summary>
          <pre className="mt-2 overflow-x-auto whitespace-pre-wrap text-xs">{source}</pre>
        </details>
      </figcaption>
    </figure>
  );
}
