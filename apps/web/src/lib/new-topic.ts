// Words and steps of the New topic dialog (EXPERIENCE.md: New topic, Calibration step).
// The questions' option ids are what the API accepts; it alone turns answers into a depth.
import type { Result } from "@/lib/api";
import { failureText } from "@/lib/messages";

export type Question = {
  id: "goal" | "background" | "depth";
  title: string;
  options: readonly { id: string; label: string }[];
};

export const OTHER_OPTION = { id: "other", label: "Other" } as const;

export const QUESTIONS: readonly Question[] = [
  {
    id: "goal",
    title: "What do you want from this topic?",
    options: [
      { id: "overview", label: "A quick overview" },
      { id: "work", label: "Skills I can use at work" },
      { id: "mastery", label: "A deep understanding" },
    ],
  },
  {
    id: "background",
    title: "How much do you know about it already?",
    options: [
      { id: "new", label: "Nothing yet" },
      { id: "some", label: "A little" },
      { id: "experienced", label: "Quite a bit" },
    ],
  },
  {
    id: "depth",
    title: "How far down should the map go?",
    options: [
      { id: "quick", label: "Only the closest prerequisites" },
      { id: "balanced", label: "A balanced map" },
      { id: "thorough", label: "All the way to the basics" },
    ],
  },
];

// The public content policy page; the page itself is part of the docs site.
export const CONTENT_POLICY_PATH = "/content-policy";
export const REFUSED_MESSAGE = "Synapse can't build a map for this topic.";
export const UNCONFIRMED_MESSAGE = "Confirm your email to start a map.";
export const LIMIT_MESSAGE =
  "You've used today's new maps. Try again tomorrow, or pick a topic that already has a map.";

export type Failure = Extract<Result<unknown>, { ok: false }>;

/** What a failed lookup shows: the refused state, the new-map limit, or a plain message. */
export type LookupFailure =
  { kind: "refused" } | { kind: "limit" } | { kind: "error"; message: string };

export function lookupFailure(failure: Failure): LookupFailure {
  if (failure.code === "topic_refused") return { kind: "refused" };
  if (failure.code === "map_allowance_exceeded") return { kind: "limit" };
  if (failure.code === "email_not_confirmed")
    return { kind: "error", message: UNCONFIRMED_MESSAGE };
  if (failure.code === "topic_unavailable") {
    return {
      kind: "error",
      message: "Topics can't be looked up right now. Try again in a moment.",
    };
  }
  return { kind: "error", message: failureText(failure) };
}

export function stepCounter(index: number, total: number): string {
  return `Question ${index + 1} of ${total}`;
}

/** `N` starts a topic unless the key is for something else: a modifier, or text being typed. */
export function isNewTopicShortcut(event: {
  key: string;
  ctrlKey: boolean;
  metaKey: boolean;
  altKey: boolean;
  target: EventTarget | null;
}): boolean {
  if (
    event.key.toLowerCase() !== "n" ||
    event.ctrlKey ||
    event.metaKey ||
    event.altKey
  )
    return false;
  const target = event.target;
  if (!(target instanceof HTMLElement)) return true;
  return !(
    target.isContentEditable ||
    ["INPUT", "TEXTAREA", "SELECT"].includes(target.tagName)
  );
}
