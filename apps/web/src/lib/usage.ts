// How Settings words the monthly LLM budget. Pure, so tests need no browser.

const MICRO_PER_CENT = 10_000;

/** "$0.31" from micro-USD. Spend rounds up to the cent, so the page never shows less than used. */
export function dollars(microUsd: number, round: "up" | "nearest" = "nearest"): string {
  const cents = microUsd / MICRO_PER_CENT;
  const whole = round === "up" ? Math.ceil(cents) : Math.round(cents);
  return `$${(whole / 100).toFixed(2)}`;
}

/** "1 Jan" from a `YYYY-MM-DD` date, read as UTC so every time zone shows the same day. */
export function resetText(resetsOn: string): string {
  const [year = 1970, month = 1, day = 1] = resetsOn.split("-").map(Number);
  const date = new Date(Date.UTC(year, month - 1, day));
  return new Intl.DateTimeFormat("en-GB", {
    day: "numeric",
    month: "short",
    timeZone: "UTC",
  }).format(date);
}

/** The reduced-mode sentence, naming the day the learner's budget resets: "... until 1 Jan." */
export function reducedNote(resetsOn: string): string {
  return `Shorter answers on a smaller model until ${resetText(resetsOn)}.`;
}

/** "$0.31 of $0.50 used · resets 1 Jan" */
export function usageLine(usage: {
  used_micro_usd: number;
  limit_micro_usd: number;
  resets_on: string;
}): string {
  return `${dollars(usage.used_micro_usd, "up")} of ${dollars(usage.limit_micro_usd)} used · resets ${resetText(usage.resets_on)}`;
}
