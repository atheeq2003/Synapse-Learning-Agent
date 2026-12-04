"use client";

import { useEffect, useState } from "react";

import { RenderError } from "@/components/tutor/render-error";
import { highlight, languageOf } from "@/lib/tutor/highlight";

/** A fenced code block, coloured by Shiki. A language with no grammar here stays plain text. */
export function CodeBlock({ source, fence }: { source: string; fence: string | undefined }) {
  const language = languageOf(fence);
  const [html, setHtml] = useState<string | null>(null);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    if (language === null) return;
    let cancelled = false;
    highlight(source, language).then(
      (result) => {
        if (!cancelled) setHtml(result);
      },
      () => {
        if (!cancelled) setFailed(true);
      },
    );
    return () => {
      cancelled = true;
    };
  }, [source, language]);

  if (failed) return <RenderError source={source} />;
  if (html !== null) {
    return (
      <div
        data-testid="code-block"
        className="tutor-code my-3 overflow-x-auto rounded-md border border-border text-sm"
        // Shiki escapes the code it colours.
        dangerouslySetInnerHTML={{ __html: html }}
      />
    );
  }
  return (
    <pre data-testid="code-block" className="my-3 overflow-x-auto rounded-md border border-border bg-muted p-3 text-sm">
      <code>{source}</code>
    </pre>
  );
}
