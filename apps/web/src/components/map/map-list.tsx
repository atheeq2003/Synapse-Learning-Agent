"use client";

import { DEMO_WRITE_TOOLTIP } from "@/lib/demo";
import { useIsDemo } from "@/components/demo-context";
import { StateChip, StateGlyph } from "@/components/states/state-chip";
import { conceptLabel } from "@/components/map/concept-node";
import { Button } from "@/components/ui/button";
import { type NodeActionKind } from "@/lib/map/actions";
import { type ListRow, listRows } from "@/lib/map/list";
import { type MapState, rootRef } from "@/lib/map/reducer";
import { showsScore } from "@/lib/states";
import { cn } from "@/lib/utils";

/** Indent per level of depth, so deeper prerequisites sit further in (px). */
const INDENT_PX = 20;

/**
 * The map as an indented list, in the canvas's order: the path with step numbers, then the rest
 * by rank. It shows the same concepts, states and actions as the canvas. Actions are off until
 * the map is stored, as they are on the canvas.
 */
export function MapList({
  state,
  path,
  chips,
  extending,
  selected = null,
  onAction,
  onOpenRoot,
}: {
  state: MapState;
  path: readonly string[] | null;
  chips?: Readonly<Record<string, string>>;
  /** Concepts whose "More depth" is running. */
  extending?: ReadonlySet<string>;
  selected?: string | null;
  onAction: (ref: string, kind: NodeActionKind) => void;
  /** Opens the topic summary. Absent while the map is still building. */
  onOpenRoot?: () => void;
}) {
  const enabled = state.status === "done";
  const root = state.nodes.find((node) => node.ref === rootRef(state));
  const rows = listRows(state, path);
  const failed = state.status === "failed";

  return (
    <div
      data-testid="map-list"
      className="h-full min-h-0 space-y-2 overflow-y-auto rounded-lg border border-border bg-canvas p-3 pb-16"
    >
      {root !== undefined && (
        <div className="flex items-center gap-2 border-b border-border pb-2">
          <span className="font-display text-node-label-root">{root.name}</span>
          {onOpenRoot !== undefined && enabled && (
            <Button size="sm" variant="outline" onClick={onOpenRoot} aria-label={`${root.name}, open topic summary`}>
              Summary
            </Button>
          )}
        </div>
      )}
      {rows.length === 0 ? (
        <p className="text-sm text-muted-foreground">No concepts to list.</p>
      ) : (
        <ol aria-label="Concepts: learning path first, then the rest" className="space-y-1">
          {rows.map((row) => (
            <ListItem
              key={row.node.ref}
              row={row}
              failed={failed}
              enabled={enabled}
              chip={chips?.[row.node.ref]}
              current={selected === row.node.ref}
              extending={extending?.has(row.node.ref) ?? false}
              onAction={onAction}
            />
          ))}
        </ol>
      )}
    </div>
  );
}

function ListItem({
  row,
  failed,
  enabled,
  chip,
  current,
  extending,
  onAction,
}: {
  row: ListRow;
  failed: boolean;
  enabled: boolean;
  chip: string | undefined;
  extending: boolean;
  current: boolean;
  onAction: (ref: string, kind: NodeActionKind) => void;
}) {
  const demo = useIsDemo();
  const { node, knowledge, step } = row;
  const state = knowledge?.state ?? "unknown";
  const hasScore = knowledge?.score != null && showsScore(state);
  const label = conceptLabel({
    name: node.name,
    knowledge: state,
    incomplete: failed,
    onPath: step !== null,
    next: step === 1,
    misconception: knowledge?.misconception,
    score: knowledge?.score,
    chip,
  });

  return (
    <li
      data-testid="list-row"
      data-knowledge={state}
      data-path={step !== null || undefined}
      className={cn(
        "flex flex-wrap items-center gap-x-3 gap-y-1 rounded-md py-1.5 pr-2",
        step !== null ? "border-l-2 border-primary pl-2" : "pl-2",
        current && "bg-muted",
      )}
      style={{ marginLeft: `${Math.max(node.depth - 1, 0) * INDENT_PX}px` }}
    >
      {step !== null && (
        <span data-testid="list-step" className={cn("w-24 shrink-0 text-xs font-medium", step === 1 ? "text-primary" : "text-muted-foreground")}>
          Step {step}
          {step === 1 && <span className="font-normal"> · start here</span>}
        </span>
      )}
      <button
        type="button"
        disabled={!enabled}
        aria-label={label}
        aria-current={current || undefined}
        onClick={() => onAction(node.ref, "open")}
        title={node.description}
        className="flex min-w-0 max-w-full items-center gap-2 rounded-sm text-left text-node-label hover:underline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring disabled:no-underline disabled:opacity-60"
      >
        <StateGlyph state={state} className="size-3.5" />
        <span className="truncate">{node.name}</span>
      </button>
      {knowledge !== undefined && (
        <StateChip
          state={state}
          misconception={knowledge.misconception}
          score={hasScore ? knowledge.score ?? null : null}
          onOpenScore={hasScore && enabled ? () => onAction(node.ref, "score") : undefined}
          testId="list-state"
        />
      )}
      {chip && <span className="text-xs text-muted-foreground">{chip}</span>}
      {extending && <span className="text-xs text-muted-foreground">Adding depth…</span>}
      <div className="ml-auto flex items-center gap-1">
        <Button
          size="sm"
          variant="outline"
          disabled={!enabled || demo}
          title={demo ? DEMO_WRITE_TOOLTIP : undefined}
          aria-label={`I know this: ${node.name}`}
          onClick={() => onAction(node.ref, "know")}
        >
          I know this
        </Button>
        <Button
          size="sm"
          variant="outline"
          disabled={!enabled || demo}
          title={demo ? DEMO_WRITE_TOOLTIP : undefined}
          aria-label={`I don't know this: ${node.name}`}
          onClick={() => onAction(node.ref, "dontKnow")}
        >
          I don&apos;t know this
        </Button>
        <Button
          size="sm"
          variant="outline"
          disabled={!enabled || extending}
          aria-label={`More depth: ${node.name}`}
          onClick={() => onAction(node.ref, "deeper")}
        >
          More depth
        </Button>
      </div>
    </li>
  );
}
