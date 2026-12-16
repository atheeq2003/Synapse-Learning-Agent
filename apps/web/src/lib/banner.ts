import { DEMO_BANNER_TEXT } from "@/lib/demo";

// Which system banner shows. Pure, so tests need no browser (UX-DR4).
// One banner at a time, in this order. Demo and the circuit breaker cannot be dismissed.

export type BannerKind = "demo" | "breaker" | "budget_spent" | "reduced" | "reconnecting";

/** Highest priority first. */
export const BANNER_ORDER: readonly BannerKind[] = [
  "demo",
  "breaker",
  "budget_spent",
  "reduced",
  "reconnecting",
];

export type BannerConditions = Partial<Record<BannerKind, boolean>>;

/** The banner to show: the first true condition in `BANNER_ORDER`, or null. */
export function pickBanner(conditions: BannerConditions): BannerKind | null {
  return BANNER_ORDER.find((kind) => conditions[kind] === true) ?? null;
}

export function isDismissible(kind: BannerKind): boolean {
  return kind !== "demo" && kind !== "breaker";
}

/** "00:00 UTC" style time of the next reset, read as UTC so every zone shows the same words. */
export function resetTimeText(resetsAt: string): string {
  const date = new Date(resetsAt);
  if (Number.isNaN(date.getTime())) return "tomorrow";
  const hours = String(date.getUTCHours()).padStart(2, "0");
  const minutes = String(date.getUTCMinutes()).padStart(2, "0");
  return `${hours}:${minutes} UTC`;
}

/** Plain text for v0.1; full styling comes later. */
export function bannerText(kind: BannerKind, resetsAt: string | null = null): string {
  switch (kind) {
    case "demo":
      return DEMO_BANNER_TEXT;
    case "breaker":
      return resetsAt === null
        ? "Synapse has reached its spending limit for today. Maps you already have still work."
        : `Synapse has reached its spending limit for today. Maps you already have still work. New ones are back at ${resetTimeText(resetsAt)}.`;
    case "budget_spent":
      return "You have used this month's budget. Your maps and threads still work. Add your own key or self-host to keep going.";
    case "reduced":
      return "Reduced mode: answers use a smaller model.";
    case "reconnecting":
      return "Reconnecting.";
  }
}
