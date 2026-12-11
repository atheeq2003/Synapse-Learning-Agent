import type { GraphCluster, GraphNode, NextStep } from "@/lib/api";

// The home page's pure helpers: where each card goes and where each graph node sits. The API
// decides what the cards and clusters are; these only turn them into links and positions.

/** The three examples offered on a first visit, in the order shown. */
export const EXAMPLE_TOPICS = ["Transformers", "Linear algebra", "Rust ownership"] as const;

/** Node and grid sizes of the graph, in px. The node width matches the map's concept node. */
export const LAYOUT = {
  nodeWidth: 208,
  nodeHeight: 52,
  columns: 3,
  gapX: 24,
  gapY: 16,
  headerHeight: 32,
  clusterGap: 48,
} as const;

export function topicHref(topicId: string): string {
  return `/topics/${topicId}`;
}

/** The topic map with a concept open in the tutor panel, or its score explainer when `explain`. */
export function conceptHref(topicId: string, conceptId: string, explain = false): string {
  const query = new URLSearchParams({ concept: conceptId });
  if (explain) query.set("explain", "1");
  return `${topicHref(topicId)}?${query.toString()}`;
}

/** The text on a card's action: "Review 3", "Start" or "Continue". */
export function actionText(step: NextStep): string {
  if (step.kind === "review") return `Review ${step.count}`;
  return step.action === "continue" ? "Continue" : "Start";
}

/** Where a card's action goes: the review session, or the concept's thread on its topic. */
export function stepHref(step: NextStep): string | null {
  if (step.kind === "review") return "/review";
  if (step.topic_id === null || step.concept_id === null) return null;
  return conceptHref(step.topic_id, step.concept_id);
}

export type Box = { x: number; y: number; width: number; height: number };
export type PlacedConcept = Box & {
  conceptId: string;
  name: string;
  state: GraphNode["state"];
  score: number | null;
  topicId: string;
};
export type Header = Box & { topicId: string; name: string };

export type Layout = { concepts: PlacedConcept[]; headers: Header[]; height: number };

/**
 * Places every topic's concepts in a grid, one block per topic with its name above it. Pure: the
 * same clusters always give the same positions, in the order the API sent them.
 */
export function clusterLayout(clusters: GraphCluster[]): Layout {
  const { nodeWidth, nodeHeight, columns, gapX, gapY, headerHeight, clusterGap } = LAYOUT;
  const concepts: Layout["concepts"] = [];
  const headers: Header[] = [];
  let top = 0;
  for (const cluster of clusters) {
    headers.push({
      topicId: cluster.topic_id,
      name: cluster.name,
      x: 0,
      y: top,
      width: columns * nodeWidth + (columns - 1) * gapX,
      height: headerHeight,
    });
    const rowsTop = top + headerHeight + gapY;
    cluster.concepts.forEach((node: GraphNode, index: number) => {
      const row = Math.floor(index / columns);
      const column = index % columns;
      concepts.push({
        conceptId: node.concept_id,
        name: node.name,
        state: node.state,
        score: node.score ?? null,
        topicId: cluster.topic_id,
        x: column * (nodeWidth + gapX),
        y: rowsTop + row * (nodeHeight + gapY),
        width: nodeWidth,
        height: nodeHeight,
      });
    });
    const rows = Math.ceil(cluster.concepts.length / columns);
    top = rowsTop + rows * (nodeHeight + gapY) + clusterGap;
  }
  return { concepts, headers, height: Math.max(top - clusterGap, 0) };
}
