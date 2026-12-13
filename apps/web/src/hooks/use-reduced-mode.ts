import { useEffect, useState } from "react";

import { api } from "@/lib/api";

/**
 * The day reduced mode lasts until, or null when this learner is not in reduced mode. It is read
 * only where budgets run (`GET /v1/usage`), and a failed read shows no badge. It reads again each
 * time `refreshKey` changes, since a reply can carry the learner past their soft cap.
 */
export function useReducedUntil(budgets: boolean, refreshKey = 0): string | null {
  const [read, setRead] = useState<{ until: string | null } | null>(null);
  useEffect(() => {
    if (!budgets) return;
    let live = true;
    void api()
      .usage()
      .then((result) => {
        if (live) {
          setRead({ until: result.ok && result.data.reduced === true ? result.data.resets_on : null });
        }
      });
    return () => {
      live = false;
    };
  }, [budgets, refreshKey]);
  return budgets ? (read?.until ?? null) : null;
}
