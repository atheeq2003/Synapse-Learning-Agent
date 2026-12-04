"use client";

import { useCallback, useEffect, useState } from "react";

import { type ProbeOffer, api } from "@/lib/api";
import { OFFER_POLL_MS } from "@/lib/probe/probe";

/**
 * What the API says about the 60-second check for a topic. It asks once the map is stored, and
 * again every few seconds while the API reports `preparing`, until `ready`.
 */
export function useProbeOffer(topicId: string, enabled: boolean) {
  const [offer, setOffer] = useState<ProbeOffer | null>(null);
  // Bumped to ask again (after a probe ends, or a start the API refused).
  const [asks, setAsks] = useState(0);
  const refresh = useCallback(() => setAsks((n) => n + 1), []);

  const status = offer?.status;
  useEffect(() => {
    if (!enabled) return;
    let live = true;
    const read = async () => {
      const result = await api().probeOffer(topicId);
      if (live && result.ok) setOffer(result.data);
    };
    if (status === undefined || asks > 0) void read();
    if (status !== "preparing") return () => void (live = false);
    const timer = setInterval(() => void read(), OFFER_POLL_MS);
    return () => {
      live = false;
      clearInterval(timer);
    };
    // `asks` only re-runs the effect.
  }, [enabled, status, topicId, asks]);

  return { offer, refresh };
}
