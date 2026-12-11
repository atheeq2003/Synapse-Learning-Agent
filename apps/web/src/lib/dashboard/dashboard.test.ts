import { describe, expect, test } from "vitest";

import type { GraphCluster, NextStep } from "@/lib/api";
import {
  LAYOUT,
  actionText,
  clusterLayout,
  conceptHref,
  stepHref,
  topicHref,
} from "@/lib/dashboard/dashboard";

const TOPIC = "11111111-1111-4111-8111-111111111111";
const OTHER = "22222222-2222-4222-8222-222222222222";
const CONCEPT = "33333333-3333-4333-8333-333333333333";

function learn(over: Partial<NextStep> = {}): NextStep {
  return {
    kind: "learn",
    action: "start",
    topic_id: TOPIC,
    concept_id: CONCEPT,
    concept_name: "Attention",
    state: "unknown",
    count: 0,
    ...over,
  };
}

function node(id: number, state: GraphCluster["concepts"][number]["state"] = "unknown") {
  return {
    concept_id: `00000000-0000-4000-8000-${String(id).padStart(12, "0")}`,
    name: `Concept ${id}`,
    state,
    score: null,
  };
}

describe("next-step cards", () => {
  test("a review card says Review with its count and opens the review session", () => {
    const review: NextStep = {
      kind: "review",
      action: "review",
      topic_id: null,
      concept_id: null,
      concept_name: null,
      state: null,
      count: 3,
    };
    expect(actionText(review)).toBe("Review 3");
    expect(stepHref(review)).toBe("/review");
  });

  test("a learning card says Start, or Continue when the concept is being learned", () => {
    expect(actionText(learn())).toBe("Start");
    expect(actionText(learn({ action: "continue", state: "learning" }))).toBe("Continue");
  });

  test("a learning card opens the concept on its topic", () => {
    expect(stepHref(learn())).toBe(`/topics/${TOPIC}?concept=${CONCEPT}`);
  });

  test("a card with no topic or concept has no link", () => {
    expect(stepHref(learn({ topic_id: null }))).toBeNull();
    expect(stepHref(learn({ concept_id: null }))).toBeNull();
  });
});

describe("links into the topic map", () => {
  test("a concept link keeps only the concept unless the score is asked for", () => {
    expect(conceptHref(TOPIC, CONCEPT)).toBe(`${topicHref(TOPIC)}?concept=${CONCEPT}`);
    expect(conceptHref(TOPIC, CONCEPT, true)).toBe(
      `${topicHref(TOPIC)}?concept=${CONCEPT}&explain=1`,
    );
  });
});

describe("clusterLayout", () => {
  test("no clusters gives an empty layout", () => {
    expect(clusterLayout([])).toEqual({ concepts: [], headers: [], height: 0 });
  });

  test("concepts fill a grid of the configured columns, one block per topic", () => {
    const clusters: GraphCluster[] = [
      {
        topic_id: TOPIC,
        name: "Transformers",
        concepts: [node(1), node(2), node(3), node(4)],
      },
      { topic_id: OTHER, name: "Calculus", concepts: [node(5)] },
    ];
    const layout = clusterLayout(clusters);
    const first = layout.concepts.filter((c) => c.topicId === TOPIC);
    expect(first).toHaveLength(4);
    expect(first.map((c) => c.x)).toEqual([0, 232, 464, 0]);
    expect(new Set(first.map((c) => c.y)).size).toBe(2);
    expect(first[0]).toMatchObject({ width: LAYOUT.nodeWidth, height: LAYOUT.nodeHeight });
    // The second block starts below the first one, and its concept sits under its header.
    const [, second] = layout.headers;
    const lastOfFirst = first[3];
    const other = layout.concepts.find((c) => c.topicId === OTHER);
    if (second === undefined || lastOfFirst === undefined || other === undefined) {
      throw new Error("expected two topic blocks");
    }
    expect(second.topicId).toBe(OTHER);
    expect(second.y).toBeGreaterThan(lastOfFirst.y);
    expect(other.y).toBeGreaterThan(second.y);
    expect(layout.height).toBeGreaterThan(second.y);
  });

  test("the same input always gives the same positions", () => {
    const clusters: GraphCluster[] = [{ topic_id: TOPIC, name: "T", concepts: [node(1), node(2)] }];
    expect(clusterLayout(clusters)).toEqual(clusterLayout(clusters));
  });

  test("keeps each concept's state and score for the node", () => {
    const layout = clusterLayout([
      {
        topic_id: TOPIC,
        name: "T",
        concepts: [{ ...node(1, "learned"), score: 0.9 }],
      },
    ]);
    expect(layout.concepts[0]).toMatchObject({ state: "learned", score: 0.9 });
  });
});
