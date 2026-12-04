// Keyboard rules of the check card (EXPERIENCE: `1`-`4` pick an option, `S` / `G` set Sure /
// Guessing, `Enter` submits or goes next). Pure: no DOM, no state.

export type Confidence = "sure" | "guessing";

/** The option a number key picks (0-based), or null when the key is not one of the options. */
export function optionForKey(key: string, optionCount: number): number | null {
  if (!/^[1-4]$/.test(key)) return null;
  const index = Number(key) - 1;
  return index < optionCount ? index : null;
}

/** `S` sets Sure and `G` sets Guessing, in either case. */
export function confidenceForKey(key: string): Confidence | null {
  const lower = key.toLowerCase();
  if (lower === "s") return "sure";
  if (lower === "g") return "guessing";
  return null;
}

/** Submit needs an answer (an option, or some words) and a confidence. Nothing is preselected. */
export function canSubmit(answer: { index: number | null; text: string }, kind: "mcq" | "free_text", confidence: Confidence | null): boolean {
  if (confidence === null) return false;
  return kind === "mcq" ? answer.index !== null : answer.text.trim().length > 0;
}

export const LEVEL_LABEL = { recall: "Recall", apply: "Apply", transfer: "Transfer" } as const;
