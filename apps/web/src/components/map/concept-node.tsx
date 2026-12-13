import { Handle, type Node, type NodeProps, Position } from "@xyflow/react";
import { RotateCw } from "lucide-react";
import { memo } from "react";

import { useFirstShow } from "@/components/map/first-show";
import { ProgressRing } from "@/components/map/progress-ring";
import { StateGlyph } from "@/components/states/state-chip";
import { UNFOLD_STAGGER_MS } from "@/lib/probe/probe";
import {
  type ConceptState,
  MISCONCEPTION_LABEL,
  STATE_LABEL,
  scoreText,
  showsScore,
} from "@/lib/states";
import { cn } from "@/lib/utils";

/** The state the API gives the concept: Unknown, Learning, Fading or Learned. */
export type ConceptKnowledge = ConceptState;

export type ConceptData = {
  name: string;
  description: string;
  knowledge: ConceptKnowledge;
  /** An open misconception flag: a rose dot on the node, "Misconception" in its label. */
  misconception?: boolean;
  /** The learner's score, when the API sent one to show. */
  score?: number | null;
  /** "Why this score?": the node's number was clicked. */
  onOpenScore?: () => void;
  /** The build stopped before the map was stored (dotted border, retry icon). */
  incomplete: boolean;
  onPath: boolean;
  next: boolean;
  /** "Preparing questions" or "Verifying" while a check of this concept is open. */
  chip?: string;
  /** Known and shown again by "Reveal": drawn at 40% opacity. */
  pruned: boolean;
  /** "More depth" is running below this concept: its children are on their way. */
  extending?: boolean;
  /** Milliseconds before this node's path highlight lights up (80 ms per step). */
  pathDelay: number;
  /** Milliseconds to wait before the entrance animation (the staggered wave of a cached map). */
  delay: number;
  /** The canvas's record of nodes already drawn: the entrance plays only on the first draw. */
  seen?: Set<string>;
  /** The probe proved this concept: it shrinks toward its dependent, `dx` / `dy` px away. */
  leaving?: { dx: number; dy: number };
  /** The probe opened this concept: it unfolds after `unfold` x 60 ms. */
  unfold?: number;
  /** A quick check moved this concept's state: Learned rings and glows, Fading crossfades. */
  arrival?: "learned" | "fading";
  /** The canvas's one tab stop: its inner controls join the tab order only here. Default true. */
  tabStop?: boolean;
  [key: string]: unknown;
};

export type ConceptFlowNode = Node<ConceptData, "concept">;

/** The screen-reader label from the Concept State Language table. */
export function conceptLabel(
  data: Pick<ConceptData, "name" | "knowledge" | "incomplete" | "onPath" | "next" | "misconception" | "score"> & {
    chip?: string;
    extending?: boolean;
  },
): string {
  const parts = [data.name, STATE_LABEL[data.knowledge]];
  if (data.score != null && showsScore(data.knowledge)) parts.push(`mastery ${scoreText(data.score)}`);
  if (data.misconception) parts.push(`${MISCONCEPTION_LABEL.toLowerCase()} open`);
  if (data.incomplete) parts.push("incomplete");
  if (data.onPath) parts.push("on the learning path");
  if (data.next) parts.push("next");
  if (data.chip) parts.push(data.chip.toLowerCase());
  if (data.extending) parts.push("adding depth");
  return parts.join(", ");
}

/** The outline of each state (Concept State Language): dashed for Unknown, solid for the rest. */
const BORDER: Record<ConceptState, string> = {
  unknown: "border-dashed border-state-unknown",
  learning: "border-solid border-state-learning",
  fading: "border-solid border-state-fading",
  learned: "border-solid border-state-learned",
};

function ConceptNodeView({ id, data }: NodeProps<ConceptFlowNode>) {
  const leaving = data.leaving;
  const unfold = data.unfold;
  const entering = useFirstShow(data.seen, id);
  const style: React.CSSProperties =
    leaving !== undefined
      ? ({ "--leave-x": `${leaving.dx}px`, "--leave-y": `${leaving.dy}px` } as React.CSSProperties)
      : { animationDelay: `${unfold === undefined ? data.delay : unfold * UNFOLD_STAGGER_MS}ms` };
  return (
    <div
      role="group"
      aria-label={conceptLabel(data)}
      data-testid="concept-node"
      data-knowledge={data.knowledge}
      data-misconception={data.misconception || undefined}
      data-incomplete={data.incomplete || undefined}
      data-leaving={leaving !== undefined || undefined}
      data-unfold={unfold}
      data-arrival={data.arrival}
      style={style}
      className={cn(
        leaving !== undefined ? "map-node-leave" : unfold !== undefined ? "map-node-unfold" : entering ? "map-node-in" : "",
        "relative flex h-[52px] w-[208px] items-center gap-2 rounded-lg border-[1.5px] bg-canvas px-3 text-node-label shadow-[var(--node-shadow)]",
        BORDER[data.knowledge],
        data.incomplete && "border-dotted",
        data.onPath && "ring-4 ring-path-glow",
        data.next && "border-primary bg-primary text-primary-foreground",
        data.pruned && "opacity-40",
      )}
    >
      {data.arrival !== undefined && (
        <span
          aria-hidden
          data-testid="arrival-ring"
          data-arrival={data.arrival}
          className={cn(
            "pointer-events-none absolute -inset-px rounded-lg",
            data.arrival === "learned" ? "map-arrive-learned" : "map-arrive-fading",
          )}
        />
      )}
      {data.onPath && (
        <span
          aria-hidden
          data-testid="path-ring"
          data-next={data.next || undefined}
          style={{ ["--path-delay" as string]: `${data.pathDelay}ms` }}
          className="map-path-ring pointer-events-none absolute -inset-1 rounded-xl ring-4 ring-path-glow"
        />
      )}
      {data.extending && <ProgressRing />}
      <Handle type="target" position={Position.Left} className="map-handle" isConnectable={false} />
      <StateGlyph state={data.knowledge} className="size-5" />
      <span className="map-node-label truncate" title={data.description}>
        {data.name}
      </span>
      {data.score != null && showsScore(data.knowledge) && (
        // Shown on hover or focus. Its click and keys stay here, so they open the explainer
        // instead of only selecting the node.
        <button
          type="button"
          data-testid="node-score"
          aria-label={`Why this score? ${data.name}, ${scoreText(data.score)}`}
          tabIndex={data.tabStop === false ? -1 : undefined}
          className="map-node-score nodrag nopan pointer-events-auto ml-auto shrink-0 rounded-sm px-1 font-mono text-score focus-visible:outline-2 focus-visible:outline-ring"
          onClick={(event) => {
            event.stopPropagation();
            data.onOpenScore?.();
          }}
          onKeyDown={(event) => {
            if (event.key === "Enter" || event.key === " ") event.stopPropagation();
          }}
        >
          {scoreText(data.score)}
        </button>
      )}
      {data.chip && (
        <span
          data-testid="node-chip"
          className="absolute -bottom-5 left-0 rounded-full border border-border bg-canvas px-2 text-xs text-muted-foreground"
        >
          {data.chip}
        </span>
      )}
      {data.misconception && (
        <span
          aria-hidden
          data-testid="misconception-dot"
          className="pointer-events-none absolute -right-1 -top-1 size-1.5 rounded-full bg-misconception"
        />
      )}
      {data.incomplete && <RotateCw aria-hidden className="ml-auto size-3.5 shrink-0 text-muted-foreground" />}
      <Handle type="source" position={Position.Right} className="map-handle" isConnectable={false} />
    </div>
  );
}

export const ConceptNode = memo(ConceptNodeView);
