import { useEffect, useState } from "react";

import { api } from "@/lib/api";
import type { BannerConditions } from "@/lib/banner";

export type SystemBannerState = { conditions: BannerConditions; breakerResetsAt: string | null };

const NONE: SystemBannerState = { conditions: {}, breakerResetsAt: null };

/** The longest a timer may wait: browsers fire larger delays at once. */
const MAX_WAIT_MS = 2_147_483_647;

/** What is true now, from `GET /v1/status` and, where budgets run, `GET /v1/usage`. A failed call
 *  shows no banner. It reads again when the tab becomes visible and when the breaker's reset time
 *  passes, so a banner never outlives the day it was shown for. Demo and reconnecting have no
 *  source yet. */
export function useSystemBanner(budgets: boolean): SystemBannerState {
  const [state, setState] = useState<SystemBannerState>(NONE);
  useEffect(() => {
    let live = true;
    let timer: ReturnType<typeof setTimeout> | undefined;

    async function read(): Promise<void> {
      const [status, usage] = await Promise.all([
        api().status(),
        budgets ? api().usage() : Promise.resolve(null),
      ]);
      if (!live) return;
      const spent =
        usage !== null &&
        usage.ok &&
        usage.data.limit_micro_usd !== null &&
        usage.data.used_micro_usd >= usage.data.limit_micro_usd;
      const reduced = usage !== null && usage.ok && usage.data.reduced === true;
      const open = status.ok && status.data.breaker_open;
      setState({
        conditions: { breaker: open, budget_spent: spent, reduced },
        breakerResetsAt: status.ok ? status.data.resets_at : null,
      });
      clearTimeout(timer);
      if (open && status.ok) {
        const wait = new Date(status.data.resets_at).getTime() - Date.now();
        if (Number.isFinite(wait)) {
          timer = setTimeout(() => void read(), Math.min(Math.max(wait, 0) + 1000, MAX_WAIT_MS));
        }
      }
    }

    function onVisible(): void {
      if (document.visibilityState === "visible") void read();
    }

    void read();
    document.addEventListener("visibilitychange", onVisible);
    return () => {
      live = false;
      clearTimeout(timer);
      document.removeEventListener("visibilitychange", onVisible);
    };
  }, [budgets]);
  return state;
}
