// Wording for the polite live region. Batches, never single nodes (EXPERIENCE.md, Accessibility).
export function addedText(count: number): string {
  return `${count} concept${count === 1 ? "" : "s"} added`;
}

export const READY_TEXT = "Map ready.";

/** What the live region should say now, given how many nodes it last announced. */
export function announcement(
  announced: number,
  shown: number,
  status: "building" | "done" | "failed",
): { text: string | null; announced: number } {
  if (status === "done") return { text: READY_TEXT, announced: shown };
  if (shown > announced) return { text: addedText(shown - announced), announced: shown };
  return { text: null, announced };
}

/** How long to batch node arrivals before announcing them. */
export const ANNOUNCE_EVERY_MS = 2000;

/** One staggered wave for a stored map: each node waits a little longer, up to a cap. */
export function enterDelay(index: number, snapshot: boolean): number {
  return snapshot ? Math.min(index * 18, 700) : 0;
}

/** Above this many nodes the map starts zoomed in, hides far labels and shows a minimap. */
export const LARGE_MAP = 80;
