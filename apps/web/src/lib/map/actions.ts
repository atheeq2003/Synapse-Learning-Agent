// The actions a concept offers, the same on the canvas menu and in the list. Labels only: what
// each action does is decided by the page and by the API.

export type NodeActionKind = "open" | "know" | "dontKnow" | "deeper" | "score" | "summary";

export type NodeAction = { kind: NodeActionKind; label: string };

/** The actions of a concept node. "Why this score?" is offered only when there is a score. */
export function conceptActions(hasScore: boolean): NodeAction[] {
  const actions: NodeAction[] = [
    { kind: "open", label: "Open tutor" },
    { kind: "know", label: "I know this" },
    { kind: "dontKnow", label: "I don't know this" },
    { kind: "deeper", label: "More depth" },
  ];
  if (hasScore) actions.push({ kind: "score", label: "Why this score?" });
  return actions;
}

/** The actions of the topic root: its summary. */
export const ROOT_ACTIONS: readonly NodeAction[] = [{ kind: "summary", label: "Open topic summary" }];
