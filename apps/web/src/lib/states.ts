/**
 * The four concept states and the words that name them. The API decides a state; the web
 * app only shows it, with the same label and the same style everywhere (Concept State Language).
 */
export type ConceptState = "unknown" | "learning" | "fading" | "learned";

export const STATE_LABEL: Record<ConceptState, string> = {
  unknown: "Unknown",
  learning: "Learning",
  fading: "Fading",
  learned: "Learned",
};

/** The misconception flag's word, on the pill and in the screen-reader label. */
export const MISCONCEPTION_LABEL = "Misconception";

/** A score as it is written everywhere: two decimals. The API computes and rounds it. */
export function scoreText(score: number): string {
  return score.toFixed(2);
}

/** The states whose chip and node carry the number (Concept State Language). */
export function showsScore(state: ConceptState): boolean {
  return state === "learning" || state === "learned";
}
