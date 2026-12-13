"use client";

import { useInstance } from "@/hooks/use-instance";
import { useReducedUntil } from "@/hooks/use-reduced-mode";
import { reducedNote } from "@/lib/usage";

/**
 * The tutor panel's reduced-mode line: shown only while the learner is past their soft cap. A new
 * `refreshKey` reads the usage again.
 */
export function ReducedModeNote({ refreshKey = 0 }: { refreshKey?: number }) {
  const instance = useInstance();
  const until = useReducedUntil(instance?.flags.budgets === true, refreshKey);
  if (until === null) return null;
  return (
    <p data-testid="reduced-mode" className="flex min-w-0 items-center gap-2 text-xs">
      <span className="shrink-0 rounded-full bg-muted px-2 py-0.5 font-medium">Reduced mode</span>
      <span className="truncate text-muted-foreground">{reducedNote(until)}</span>
    </p>
  );
}
