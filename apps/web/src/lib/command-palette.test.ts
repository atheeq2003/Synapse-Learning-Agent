import { describe, expect, test } from "vitest";

import type { GraphCluster, TopicListItem } from "@/lib/api";

import {
  ACTION_ITEMS,
  MAX_RESULTS,
  type PaletteItem,
  contentItems,
  filterItems,
} from "./command-palette";

const TOPIC_A = "11111111-1111-4111-8111-111111111111";
const TOPIC_B = "22222222-2222-4222-8222-222222222222";

const topic = (id: string, name: string): TopicListItem =>
  ({
    topic_id: id,
    concept_id: id,
    name,
    created_at: "2026-12-01T10:00:00Z",
    map_ready: true,
    counts: { learned: 0, fading: 0, learning: 0, unknown: 0, total: 0 },
  }) as TopicListItem;

const clusters: GraphCluster[] = [
  {
    topic_id: TOPIC_A,
    name: "Calculus",
    concepts: [
      { concept_id: "c1", name: "Derivatives", state: "learned", score: 0.9 },
      { concept_id: "c2", name: "Integrals", state: "unknown", score: null },
    ],
  },
  {
    topic_id: TOPIC_B,
    name: "Python",
    concepts: [{ concept_id: "c3", name: "Derivative tricks", state: "learning", score: 0.2 }],
  },
];

const items = contentItems([topic(TOPIC_A, "Calculus"), topic(TOPIC_B, "Python")], clusters);
const everything = [...ACTION_ITEMS, ...items];

const labels = (list: PaletteItem[]) => list.map((item) => item.label);

describe("contentItems", () => {
  test("lists each topic and each concept with where it leads", () => {
    const derivatives = items.find((i) => i.label === "Derivatives");
    expect(derivatives?.group).toBe("Concepts");
    expect(derivatives?.target).toEqual({
      kind: "href",
      href: `/topics/${TOPIC_A}?concept=c1`,
    });
    expect(items.find((i) => i.label === "Calculus")?.target).toEqual({
      kind: "href",
      href: `/topics/${TOPIC_A}`,
    });
  });

  test("a concept can be found by the topic it belongs to", () => {
    expect(labels(filterItems(everything, "python"))).toContain("Derivative tricks");
  });
});

describe("filterItems", () => {
  test("an empty query lists the actions first, then the content", () => {
    expect(filterItems(everything, "").slice(0, ACTION_ITEMS.length)).toEqual(ACTION_ITEMS);
  });

  test("matches a word anywhere, ignoring case", () => {
    expect(labels(filterItems(everything, "DERIV"))).toEqual([
      "Derivatives",
      "Derivative tricks",
    ]);
  });

  test("every word of the query must match", () => {
    expect(labels(filterItems(everything, "derivatives python"))).toEqual([]);
    expect(labels(filterItems(everything, "integrals calc"))).toEqual(["Integrals"]);
  });

  test("a label that starts with the query ranks before a match only on the hint", () => {
    // "Calculus" (the topic) starts with the query; the concepts only match on their topic's name.
    expect(labels(filterItems(everything, "calc"))[0]).toBe("Calculus");
    expect(labels(filterItems(everything, "calc"))).toEqual([
      "Calculus",
      "Derivatives",
      "Integrals",
    ]);
  });

  test("finds the actions by name and by a related word", () => {
    expect(labels(filterItems(everything, "review"))).toContain("Start reviews");
    expect(labels(filterItems(everything, "shortcut"))).toEqual(["Keyboard shortcuts"]);
  });

  test("no match gives an empty list", () => {
    expect(filterItems(everything, "zzz")).toEqual([]);
  });

  test("caps the results so a large graph stays quick", () => {
    const many: PaletteItem[] = Array.from({ length: MAX_RESULTS + 20 }, (_, i) => ({
      id: `x${i}`,
      group: "Concepts" as const,
      label: `Concept ${i}`,
      hint: "",
      target: { kind: "href" as const, href: "/" },
    }));
    expect(filterItems(many, "concept")).toHaveLength(MAX_RESULTS);
  });
});
