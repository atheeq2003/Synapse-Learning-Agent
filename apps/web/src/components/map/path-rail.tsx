import { Fragment } from "react";

import { Button } from "@/components/ui/button";
import { PATH_STEP_MS } from "@/lib/map/personal";
import { type MapState } from "@/lib/map/reducer";
import { cn } from "@/lib/utils";

/** The learning path as the API ordered it: chips joined by connectors. Nothing is computed here. */
export function PathRail({
  state,
  path,
  onFocus,
}: {
  state: MapState;
  path: readonly string[];
  onFocus: (ref: string, chip: HTMLElement) => void;
}) {
  const names = new Map(state.nodes.map((node) => [node.ref, node.name]));
  return (
    <nav aria-label="Learning path" data-testid="path-rail" className="overflow-x-auto pb-1">
      <ol className="flex w-max items-center gap-0">
        {path.map((ref, index) => (
          <Fragment key={ref}>
            {index > 0 && (
              <li aria-hidden className="map-path-step h-0.5 w-5 bg-primary" style={{ animationDelay: `${index * PATH_STEP_MS}ms` }} />
            )}
            <li className="map-path-step flex flex-col items-start gap-0.5" style={{ animationDelay: `${index * PATH_STEP_MS}ms` }}>
              {index === 0 && (
                <span className="text-xs font-medium text-primary" data-testid="start-here">
                  Start here
                </span>
              )}
              <button
                type="button"
                onClick={(event) => onFocus(ref, event.currentTarget)}
                data-testid="path-chip"
                data-current={index === 0 || undefined}
                aria-label={`${names.get(ref) ?? ref}, step ${index + 1} of ${path.length}${index === 0 ? ", start here" : ""}`}
                className={cn(
                  "flex h-9 max-w-52 items-center gap-2 rounded-full border px-3 text-sm focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary",
                  index === 0
                    ? "border-primary bg-primary text-primary-foreground"
                    : "border-border bg-canvas hover:bg-muted",
                )}
              >
                <span
                  aria-hidden
                  className={cn(
                    "flex size-4 shrink-0 items-center justify-center rounded-full border-[1.5px] border-dashed",
                    index === 0 ? "border-primary-foreground" : "border-state-unknown",
                  )}
                >
                </span>
                <span className="truncate">{names.get(ref) ?? ref}</span>
              </button>
            </li>
          </Fragment>
        ))}
      </ol>
    </nav>
  );
}

/** Shown in place of the rail when the path is empty (UX-DR15). */
export function EverythingKnown({
  topic,
  canReveal,
  onStart,
  onReveal,
}: {
  topic: string;
  canReveal: boolean;
  onStart: () => void;
  onReveal: () => void;
}) {
  return (
    <div data-testid="everything-known" className="flex flex-wrap items-center gap-3 rounded-lg border border-border bg-muted px-3 py-2 text-sm">
      <p className="font-medium">Everything known</p>
      <p className="text-muted-foreground">You already know every prerequisite here.</p>
      <Button size="sm" onClick={onStart}>
        Start {topic}
      </Button>
      {canReveal && (
        <Button size="sm" variant="outline" onClick={onReveal}>
          Reveal known concepts
        </Button>
      )}
    </div>
  );
}
