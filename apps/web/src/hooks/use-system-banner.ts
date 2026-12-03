import { useEffect, useState } from "react";

import { api } from "@/lib/api";
import type { BannerConditions } from "@/lib/banner";

export type SystemBannerState = { conditions: BannerConditions; breakerResetsAt: string | null };

const NONE: SystemBannerState = { conditions: {}, breakerResetsAt: null };

/** What is true now, from `GET /v1/status` and, where budgets run, `GET /v1/usage`. A failed call
 *  shows no banner. Demo, reduced mode and reconnecting have no source yet. */
export function useSystemBanner(budgets: boolean): SystemBannerState {
  const [state, setState] = useState<SystemBannerState>(NONE);
  useEffect(() => {
    let live = true;
    void (async () => {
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
      setState({
        conditions: { breaker: status.ok && status.data.breaker_open, budget_spent: spent },
        breakerResetsAt: status.ok ? status.data.resets_at : null,
      });
    })();
    return () => {
      live = false;
    };
  }, [budgets]);
  return state;
}
