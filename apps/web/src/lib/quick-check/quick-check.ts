// The quick check's words and the map motion it asks for. The API decides every state and every
// score; these helpers only say what it sent.
import { type ConceptState, STATE_LABEL, scoreText, showsScore } from "@/lib/states";

/** How often a "Preparing questions" check asks the API again (ms). */
export const QUICK_POLL_MS = 2000;

/** How long a node keeps its arrival animation before the overlay goes (ms). Learned takes 500 ms
 * for the ring and 600 ms for the glow after it; Fading takes 300 ms. */
export const ARRIVAL_MS = 1200;

/** The motion a node plays when its state moved during a check. Other states play none. */
export type Arrival = "learned" | "fading";

export function arrivalFor(state: ConceptState): Arrival | null {
  if (state === "learned") return "learned";
  if (state === "fading") return "fading";
  return null;
}

/** The sentence that says a state moved, e.g. "Gradient descent is now Learned, mastery 0.84". */
export function announcement(name: string, state: ConceptState, score: number | null): string {
  const mastery = score !== null && showsScore(state) ? `, mastery ${scoreText(score)}` : "";
  return `${name} is now ${STATE_LABEL[state]}${mastery}`;
}

/** "2 of 4": the question number and the number of questions. */
export function progressText(position: number, total: number): string {
  return `${position} of ${total}`;
}
