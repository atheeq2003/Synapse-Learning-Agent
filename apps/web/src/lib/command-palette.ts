// The command palette's entries and how a query narrows them. The API sends the topics
// and the concepts; this file only lists them and matches text. It decides no state or path.
import type { GraphCluster, TopicListItem } from "@/lib/api";
import { conceptHref, topicHref } from "@/lib/dashboard/dashboard";

export const MAX_RESULTS = 50;

export type PaletteTarget =
  | { kind: "new-topic" }
  | { kind: "shortcuts" }
  | { kind: "href"; href: string };

export type PaletteItem = {
  id: string;
  group: "Actions" | "Go to" | "Topics" | "Concepts";
  label: string;
  /** Extra words the query can match, such as the topic a concept belongs to. */
  hint: string;
  target: PaletteTarget;
};

/** Always listed: the things an engineer reaches for first. */
export const ACTION_ITEMS: readonly PaletteItem[] = [
  { id: "action:new-topic", group: "Actions", label: "New topic", hint: "start add", target: { kind: "new-topic" } },
  { id: "action:reviews", group: "Actions", label: "Start reviews", hint: "review due", target: { kind: "href", href: "/review" } },
  { id: "action:ask", group: "Actions", label: "Ask Synapse", hint: "ask agent learn explain plan", target: { kind: "href", href: "/#ask" } },
  { id: "action:shortcuts", group: "Actions", label: "Keyboard shortcuts", hint: "help keys", target: { kind: "shortcuts" } },
  { id: "go:dashboard", group: "Go to", label: "Dashboard", hint: "home", target: { kind: "href", href: "/" } },
  { id: "go:memory", group: "Go to", label: "Memory", hint: "notes", target: { kind: "href", href: "/memory" } },
];

/** The topics and concepts the learner can jump to, from what the API sent. */
export function contentItems(
  topics: readonly TopicListItem[],
  clusters: readonly GraphCluster[],
): PaletteItem[] {
  const topicNames = new Map(topics.map((t) => [t.topic_id, t.name]));
  const items: PaletteItem[] = topics.map((topic) => ({
    id: `topic:${topic.topic_id}`,
    group: "Topics",
    label: topic.name,
    hint: "topic",
    target: { kind: "href", href: topicHref(topic.topic_id) },
  }));
  for (const cluster of clusters) {
    for (const concept of cluster.concepts) {
      items.push({
        id: `concept:${concept.concept_id}`,
        group: "Concepts",
        label: concept.name,
        hint: `${cluster.name} ${topicNames.get(cluster.topic_id) ?? ""}`.trim(),
        target: { kind: "href", href: conceptHref(cluster.topic_id, concept.concept_id) },
      });
    }
  }
  return items;
}

/**
 * The entries that match a query. Every word of the query must appear in the label or hint; a
 * label that starts with the whole query ranks first. Empty query: the entries in their order.
 */
export function filterItems(items: readonly PaletteItem[], query: string): PaletteItem[] {
  const q = query.trim().toLowerCase();
  if (q === "") return items.slice(0, MAX_RESULTS);
  const words = q.split(/\s+/);
  const scored: { item: PaletteItem; rank: number }[] = [];
  for (const item of items) {
    const label = item.label.toLowerCase();
    const haystack = `${label} ${item.hint.toLowerCase()}`;
    if (!words.every((word) => haystack.includes(word))) continue;
    scored.push({ item, rank: label.startsWith(q) ? 0 : label.includes(q) ? 1 : 2 });
  }
  // Array.prototype.sort is stable, so equal ranks keep the API's order.
  scored.sort((a, b) => a.rank - b.rank);
  return scored.slice(0, MAX_RESULTS).map((s) => s.item);
}
