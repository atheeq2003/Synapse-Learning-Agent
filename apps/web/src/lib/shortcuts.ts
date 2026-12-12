// Global keyboard shortcuts of the signed-in app. `N` stays in
// new-topic.ts, where the New topic dialog owns it. This file holds the palette key, the `G` chords
// and `?`, as pure functions so the handler can be tested without a browser.

export type ShortcutAction = "go-dashboard" | "go-review" | "go-memory" | "show-shortcuts";

export type KeyInput = {
  key: string;
  ctrlKey: boolean;
  metaKey: boolean;
  altKey: boolean;
  target: EventTarget | null;
};

/** A `G` that is waiting for its second key, and when it was pressed (ms). */
export type ChordState = { at: number } | null;

/** How long the second key of a chord may come after the first. */
export const CHORD_WINDOW_MS = 1500;

export const CHORD_ROUTES = new Map<string, { action: ShortcutAction; href: string }>([
  ["d", { action: "go-dashboard", href: "/" }],
  ["r", { action: "go-review", href: "/review" }],
  ["m", { action: "go-memory", href: "/memory" }],
]);

/** The shortcut list the `?` dialog shows, in reading order. */
export const SHORTCUT_LIST: readonly { keys: readonly string[]; label: string }[] = [
  { keys: ["Ctrl", "K"], label: "Open the command palette (⌘K on Mac)" },
  { keys: ["N"], label: "Start a new topic" },
  { keys: ["G", "D"], label: "Go to Dashboard" },
  { keys: ["G", "R"], label: "Go to Review" },
  { keys: ["G", "M"], label: "Go to Memory" },
  { keys: ["?"], label: "Show this list" },
];

/** True while the learner is typing: a text field, a text area, a select or editable text. */
export function isTypingTarget(target: EventTarget | null): boolean {
  if (!(target instanceof HTMLElement)) return false;
  return (
    target.isContentEditable || ["INPUT", "TEXTAREA", "SELECT"].includes(target.tagName)
  );
}

/**
 * True while any dialog is open on the page. The keys then belong to that dialog, so a shortcut
 * cannot jump the learner away from a form they are filling in. Radix marks an open dialog with
 * `role="dialog"` and `data-state="open"`; a closing one reads `closed`.
 */
export function anyDialogOpen(root: ParentNode = document): boolean {
  return root.querySelector('[role="dialog"][data-state="open"]') !== null;
}

/** `Ctrl+K` or `⌘K`. It works while typing too, as it does in editors. */
export function isPaletteKey(
  event: Pick<KeyInput, "key" | "ctrlKey" | "metaKey" | "altKey"> & { shiftKey?: boolean },
): boolean {
  return (
    event.key.toLowerCase() === "k" &&
    (event.ctrlKey || event.metaKey) &&
    !event.altKey &&
    !event.shiftKey
  );
}

/**
 * One key press through the global shortcuts. Returns the action to run (or null) and the chord
 * state to keep for the next key. Modifier keys and typing in a field never fire a shortcut.
 */
export function shortcutFor(
  event: KeyInput,
  chord: ChordState,
  now: number,
): { action: ShortcutAction | null; chord: ChordState } {
  if (event.ctrlKey || event.metaKey || event.altKey || isTypingTarget(event.target)) {
    return { action: null, chord: null };
  }
  const key = event.key.toLowerCase();
  if (chord !== null && now - chord.at <= CHORD_WINDOW_MS) {
    // The second key ends the chord whether or not it is a route; anything else is ignored.
    return { action: CHORD_ROUTES.get(key)?.action ?? null, chord: null };
  }
  if (key === "g") return { action: null, chord: { at: now } };
  if (event.key === "?") return { action: "show-shortcuts", chord: null };
  return { action: null, chord: null };
}

/** Where a chord action goes. `show-shortcuts` has no route. */
export function routeFor(action: ShortcutAction): string | null {
  for (const { action: a, href } of CHORD_ROUTES.values()) {
    if (a === action) return href;
  }
  return null;
}
