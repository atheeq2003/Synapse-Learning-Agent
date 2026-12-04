/** A failed math, diagram or code render: the source stays readable, with a note. */
export function RenderError({ source, block = true }: { source: string; block?: boolean }) {
  const note = <span className="text-xs text-muted-foreground"> Couldn&apos;t render</span>;
  if (!block) {
    return (
      <span data-testid="render-error">
        <code>{source}</code>
        {note}
      </span>
    );
  }
  return (
    <div data-testid="render-error" className="my-3 space-y-1">
      <pre className="overflow-x-auto rounded-md border border-border bg-muted p-3 text-sm">
        <code>{source}</code>
      </pre>
      <p className="text-xs text-muted-foreground">Couldn&apos;t render</p>
    </div>
  );
}
