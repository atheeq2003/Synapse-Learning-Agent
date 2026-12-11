"use client";

import { useEffect, useState } from "react";

import { api } from "@/lib/api";

/**
 * A small count of days in a row with a completed check or review, under the dashboard heading.
 * It is information only: no warning, no alert, no reminder. When the count cannot be loaded it
 * is left out, and the rest of the page is unaffected.
 */
export function StreakCounter() {
  const [days, setDays] = useState<number | null>(null);

  useEffect(() => {
    let live = true;
    void api()
      .streak(browserZone())
      .then((result) => {
        if (live && result.ok) setDays(result.data.days);
      });
    return () => {
      live = false;
    };
  }, []);

  if (days === null) return null;
  return (
    <p data-testid="streak-counter" className="text-sm text-muted-foreground">
      {streakText(days)}
    </p>
  );
}

/** The browser's IANA zone, so the count follows the learner's local midnight. */
function browserZone(): string | undefined {
  return Intl.DateTimeFormat().resolvedOptions().timeZone || undefined;
}

/** "3 days in a row", or "No days in a row yet" at zero. */
export function streakText(days: number): string {
  if (days === 0) return "No days in a row yet";
  return `${days} ${days === 1 ? "day" : "days"} in a row`;
}
