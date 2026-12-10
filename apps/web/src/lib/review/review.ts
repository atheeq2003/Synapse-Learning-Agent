// The review session's words and the summary it shows. The API decides what is due, what is served
// and every state; these helpers only say what it sent.
import { type ConceptState, STATE_LABEL } from "@/lib/states";

/** "47 due. This session covers the 20 most overdue." when the backlog is bigger than the cap. */
export function dueHeadline(dueTotal: number, cap: number): string {
  if (dueTotal > cap) {
    return `${dueTotal} due. This session covers the ${cap} most overdue.`;
  }
  return `${dueTotal} ${dueTotal === 1 ? "review" : "reviews"} due.`;
}

/** "Last reviewed 12 days ago", "Last reviewed 1 day ago", "Last reviewed today". */
export function lastReviewedText(days: number): string {
  if (days <= 0) return "Last reviewed today";
  return `Last reviewed ${days} ${days === 1 ? "day" : "days"} ago`;
}

/** The weekday of an instant, as the learner's browser shows it: "Tuesday". */
export function weekdayOf(instant: string): string {
  return new Intl.DateTimeFormat("en", { weekday: "long" }).format(new Date(instant));
}

/** "Nothing due. Next review Tuesday." or "Nothing due." when no review is scheduled. */
export function nothingDueText(nextDueAt: string | null): string {
  return nextDueAt === null
    ? "Nothing due."
    : `Nothing due. Next review ${weekdayOf(nextDueAt)}.`;
}

/** The note for a session without written answers: the day the budget resets, or nothing. */
export function gradingNote(available: boolean, resetsOn: string | null): string | null {
  if (available) return null;
  if (resetsOn === null) return "Written answers are not available on this instance right now.";
  return `Written answers come back when your budget resets on ${dateText(resetsOn)}.`;
}

/** "1 review will be ready later." or "3 reviews will be ready later." */
export function readyLaterText(count: number): string {
  return `${count} ${count === 1 ? "review" : "reviews"} will be ready later.`;
}

/** "Vanishing gradients: Fading → Learned". */
export function stateChangeText(name: string, from: ConceptState, to: ConceptState): string {
  return `${name}: ${STATE_LABEL[from]} → ${STATE_LABEL[to]}`;
}

/** "Tue 15 Dec" for a date-only value (`YYYY-MM-DD`), read as a calendar day. */
export function dateText(day: string): string {
  const [year = 1970, month = 1, date = 1] = day.split("-").map(Number);
  return new Intl.DateTimeFormat("en", { dateStyle: "medium", timeZone: "UTC" }).format(
    new Date(Date.UTC(year, month - 1, date)),
  );
}
