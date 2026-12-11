import { RotateCw } from "lucide-react";

import { Button } from "@/components/ui/button";
import { knownCountText } from "@/lib/map/personal";
import type { Connection } from "@/lib/map/stream";
import type { MapState } from "@/lib/map/reducer";

export function toolbarText(state: MapState): string {
  const count = state.nodes.length;
  const noun = `concept${count === 1 ? "" : "s"}`;
  if (state.status === "failed") return "The map stopped building.";
  if (state.status === "done" || state.source === "snapshot") {
    return `${count} ${noun}`;
  }
  return `Building map · ${count} ${noun} so far`;
}

/** The two ways to read the map: the canvas, or the list that is its accessible equivalent. */
export type MapView = "map" | "list";

/** The bar over the canvas. Retry shows only after the build stopped. */
export function MapToolbar({
  state,
  connection,
  retrying,
  retryError,
  onRetry,
  reveal,
  onToggleReveal,
  view,
  onViewChange,
}: {
  state: MapState;
  connection: Connection;
  retrying: boolean;
  retryError: string | null;
  onRetry: () => void;
  /** Known concepts are shown again (remembered per topic). */
  reveal: boolean;
  onToggleReveal: () => void;
  view: MapView;
  onViewChange: (view: MapView) => void;
}) {
  const failed = state.status === "failed";
  return (
    <div className="flex flex-wrap items-center gap-3 text-sm" data-testid="map-toolbar">
      <p className="font-medium">{toolbarText(state)}</p>
      <div role="group" aria-label="Map or list" className="flex items-center gap-1">
        {(["map", "list"] as const).map((option) => (
          <Button
            key={option}
            size="sm"
            variant={view === option ? "default" : "outline"}
            aria-pressed={view === option}
            data-testid={`map-view-${option}`}
            onClick={() => onViewChange(option)}
          >
            {option === "map" ? "Map" : "List"}
          </Button>
        ))}
      </div>
      {failed && (
        <Button size="sm" variant="outline" onClick={onRetry} disabled={retrying}>
          <RotateCw aria-hidden />
          Retry
        </Button>
      )}
      {state.status === "done" && (state.knownHidden > 0 || reveal) && (
        <Button size="sm" variant="ghost" onClick={onToggleReveal} aria-pressed={reveal}>
          {knownCountText(state.knownHidden, reveal)} · {reveal ? "Hide" : "Reveal"}
        </Button>
      )}
      {connection === "reconnecting" && state.status === "building" && (
        <p role="status" className="rounded-md bg-notice px-2 py-1 text-notice-foreground">
          Reconnecting…
        </p>
      )}
      {retryError !== null && (
        <p role="alert" className="text-destructive">
          {retryError}
        </p>
      )}
    </div>
  );
}
