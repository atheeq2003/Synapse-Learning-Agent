import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogTitle } from "@/components/ui/dialog";
import { knownCountText } from "@/lib/map/personal";
import { type MapState, rootRef } from "@/lib/map/reducer";

/** The topic root opens this: path length and state counts, and the Reveal toggle (UX-DR7). */
export function TopicSummary({
  open,
  onOpenChange,
  state,
  reveal,
  onToggleReveal,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  state: MapState;
  reveal: boolean;
  onToggleReveal: () => void;
}) {
  const root = rootRef(state);
  const name = state.nodes.find((node) => node.ref === root)?.name ?? "Topic";
  const steps = state.path?.length ?? 0;
  const known = Object.entries(state.knowledge).filter(([ref, k]) => ref !== root && k.state === "known").length;
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent>
        <DialogTitle className="font-display text-xl">{name}</DialogTitle>
        <DialogDescription className="sr-only">Summary of this topic map</DialogDescription>
        <dl className="grid grid-cols-2 gap-2 text-sm" data-testid="topic-summary">
          <dt className="text-muted-foreground">Path length</dt>
          <dd>{steps === 0 ? "Nothing left to learn" : `${steps} concept${steps === 1 ? "" : "s"}`}</dd>
          <dt className="text-muted-foreground">Known</dt>
          <dd>{known}</dd>
          <dt className="text-muted-foreground">To learn</dt>
          <dd>{steps}</dd>
        </dl>
        {(state.knownHidden > 0 || reveal) && (
          <Button variant="outline" onClick={onToggleReveal} aria-pressed={reveal}>
            {reveal ? "Hide known concepts" : "Reveal known concepts"} ({knownCountText(state.knownHidden, reveal)})
          </Button>
        )}
      </DialogContent>
    </Dialog>
  );
}
