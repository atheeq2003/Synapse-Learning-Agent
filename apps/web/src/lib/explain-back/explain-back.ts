// Explain it back: the words around the explanation and what the learner may send. The API grades
// the explanation and decides every state; these helpers only say what was typed and what came back.

/** The prompt above the textarea, for one concept. */
export function promptFor(conceptName: string): string {
  return `Explain ${conceptName} in your own words, as if to a colleague.`;
}

/** Words as the learner counts them: runs of non-blank characters. */
export function wordCount(text: string): number {
  return text.split(/\s+/).filter((word) => word !== "").length;
}

/** "1 word" or "12 words". */
export function wordCountText(text: string): string {
  const words = wordCount(text);
  return words === 1 ? "1 word" : `${words} words`;
}

/** Matches the API's rule: one word or less is refused, so nothing is sent for it. */
export const MIN_WORDS = 2;
export const MAX_CHARS = 2000;

/** Why the text is not sent, as a short hint; null when it may be sent. */
export function refusalHint(text: string): string | null {
  if (text.length > MAX_CHARS) return `Keep it under ${MAX_CHARS.toLocaleString("en-US")} characters.`;
  const words = wordCount(text);
  if (words === 0) return "Write a sentence or two in your own words first.";
  if (words < MIN_WORDS) return "Add a few more words. One word is not an explanation.";
  return null;
}

export type PointResult = "covered" | "missed" | "misconception";

export const RESULT_LABEL: Record<PointResult, string> = {
  covered: "Covered",
  missed: "Missed",
  misconception: "Misconception",
};

/** The points the learner missed, in the order the API sent them. */
export function missedPoints<T extends { result: PointResult }>(points: readonly T[]): T[] {
  return points.filter((point) => point.result === "missed");
}

/** The question the tutor is asked about a missed point. */
export function askAboutPoint(conceptName: string, pointText: string): string {
  return `I missed this point about ${conceptName}: "${pointText}". Can you explain it?`;
}
