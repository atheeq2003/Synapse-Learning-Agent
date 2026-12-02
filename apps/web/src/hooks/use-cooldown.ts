import { useCallback, useEffect, useState } from "react";

/** A wait after a 429: `remaining` counts down in seconds; the form is usable at zero. */
export function useCooldown() {
  const [remaining, setRemaining] = useState(0);

  useEffect(() => {
    if (remaining <= 0) return;
    const timer = setTimeout(() => setRemaining((seconds) => seconds - 1), 1000);
    return () => clearTimeout(timer);
  }, [remaining]);

  const start = useCallback((seconds: number | null) => setRemaining(Math.max(seconds ?? 5, 1)), []);
  return { remaining, waiting: remaining > 0, start };
}
