import { CircleCheck, Clock } from "lucide-react";

import {
  type ConceptState,
  MISCONCEPTION_LABEL,
  STATE_LABEL,
  scoreText,
  showsScore,
} from "@/lib/states";
import { cn } from "@/lib/utils";

/**
 * The indicator of a state: a dashed ring (Unknown), a half-filled ring (Learning), a disc with a
 * clock (Fading) or a disc with a check (Learned). Colour is never the only signal.
 */
export function StateGlyph({ state, className }: { state: ConceptState; className?: string }) {
  if (state === "learned") {
    return (
      <span aria-hidden className={cn("flex size-4 shrink-0 items-center justify-center rounded-full bg-state-learned text-canvas", className)}>
        <CircleCheck className="size-3" />
      </span>
    );
  }
  if (state === "fading") {
    return (
      <span aria-hidden className={cn("flex size-4 shrink-0 items-center justify-center rounded-full bg-state-fading text-canvas", className)}>
        <Clock className="size-3" />
      </span>
    );
  }
  if (state === "learning") {
    return (
      <span
        aria-hidden
        className={cn("size-4 shrink-0 rounded-full border-[1.5px] border-state-learning bg-[linear-gradient(to_right,var(--state-learning)_50%,transparent_50%)]", className)}
      />
    );
  }
  return <span aria-hidden className={cn("size-4 shrink-0 rounded-full border-[1.5px] border-dashed border-state-unknown", className)} />;
}

/** The misconception pill: a rose badge with the word, shown beside a state chip. */
export function MisconceptionPill() {
  return (
    <span data-testid="misconception-pill" className="inline-flex items-center rounded-full bg-misconception px-2 py-0.5 text-xs font-medium text-background">
      {MISCONCEPTION_LABEL}
    </span>
  );
}

/**
 * A state chip: the glyph, the state's word, its score and, when a misconception is open, its
 * pill. When the API sent a score and `onOpenScore` is given, the chip is a button that explains it.
 */
export function StateChip({
  state,
  misconception = false,
  score = null,
  onOpenScore,
  testId = "state-chip",
}: {
  state: ConceptState;
  misconception?: boolean;
  score?: number | null;
  onOpenScore?: () => void;
  /** Set when one screen shows two chips (a row and the panel opened from it). */
  testId?: string;
}) {
  const number = score !== null && showsScore(state) ? scoreText(score) : null;
  const pill = "inline-flex items-center gap-1.5 rounded-full border border-border px-2 py-0.5 text-xs font-medium text-foreground";
  const body = (
    <>
      <StateGlyph state={state} className="size-3.5" />
      {STATE_LABEL[state]}
      {number !== null && (
        <>
          {" "}
          <span className="font-mono">{number}</span>
        </>
      )}
    </>
  );
  return (
    <span data-testid={testId} data-state={state} className="inline-flex flex-wrap items-center gap-1.5">
      {score !== null && onOpenScore !== undefined ? (
        <button
          type="button"
          onClick={onOpenScore}
          title="Why this score?"
          className={cn(pill, "hover:bg-muted focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring")}
        >
          {body}
          <span className="sr-only">, why this score?</span>
        </button>
      ) : (
        <span className={pill}>{body}</span>
      )}
      {misconception && <MisconceptionPill />}
    </span>
  );
}
