// How the sessions page words a session's place and time. Pure, so tests need no browser.

const DATE = new Intl.DateTimeFormat("en", { dateStyle: "medium", timeStyle: "short" });

/** "Germany" for "DE"; "Unknown location" when there is no code or it is not a region. */
export function placeText(country: string | null): string {
  if (!country) return "Unknown location";
  try {
    return new Intl.DisplayNames(["en"], { type: "region" }).of(country) ?? "Unknown location";
  } catch {
    return "Unknown location";
  }
}

/** "Active now" within five minutes of `now`, else the date and time. */
export function lastActiveText(lastSeen: string, now: Date = new Date()): string {
  const seen = new Date(lastSeen);
  if (now.getTime() - seen.getTime() < 5 * 60 * 1000) return "Active now";
  return DATE.format(seen);
}
