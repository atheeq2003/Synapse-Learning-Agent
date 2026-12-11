// Keys for moving around the canvas. Pure: positions come in from the caller.

export type Direction = "up" | "down" | "left" | "right";

export type Point = { ref: string; x: number; y: number };

const ARROWS: Record<string, Direction> = {
  ArrowUp: "up",
  ArrowDown: "down",
  ArrowLeft: "left",
  ArrowRight: "right",
};

export function directionOf(key: string): Direction | null {
  return ARROWS[key] ?? null;
}

/**
 * The node nearest to `from` in a direction. A node counts only when it lies ahead of `from` in
 * that direction; a node straight ahead beats one off to the side (sideways distance counts
 * twice). Null when nothing is ahead.
 */
export function nearestNode(from: Point, others: readonly Point[], direction: Direction): string | null {
  let best: { ref: string; score: number } | null = null;
  for (const other of others) {
    if (other.ref === from.ref) continue;
    const dx = other.x - from.x;
    const dy = other.y - from.y;
    const [ahead, across] =
      direction === "left" ? [-dx, dy]
      : direction === "right" ? [dx, dy]
      : direction === "up" ? [-dy, dx]
      : [dy, dx];
    if (ahead <= 0) continue;
    const score = ahead + 2 * Math.abs(across);
    if (best === null || score < best.score) best = { ref: other.ref, score };
  }
  return best?.ref ?? null;
}
