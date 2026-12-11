// The map as an ordered list. Pure: the order comes from the API's path and the stored depth;
// nothing here decides a state, a path or what is hidden.
import { type MapNodeView, type MapState, type NodeKnowledge, rootRef } from "@/lib/map/reducer";

/** Screens narrower than this start on the list view */
export const NARROW_QUERY = "(max-width: 767px)";

export type ListRow = {
  node: MapNodeView;
  knowledge: NodeKnowledge | undefined;
  /** 1-based place on the learning path, or null when the concept is not on it. */
  step: number | null;
};

/**
 * The concepts in list order: the learning path first, in path order, then the rest by rank.
 * The rank is the API's order for a map: deepest first, then the order the map stored them
 * (the stream sends them in that order), so ties keep the stream order. The topic root is not a
 * concept and is left out. Pass the nodes already filtered by what is shown.
 */
export function listRows(state: MapState, path: readonly string[] | null): ListRow[] {
  const root = rootRef(state);
  const concepts = state.nodes.filter((node) => node.ref !== root);
  const byRef = new Map(concepts.map((node) => [node.ref, node]));
  const row = (node: MapNodeView, step: number | null): ListRow => ({
    node,
    knowledge: state.knowledge[node.ref],
    step,
  });

  const onPath = new Set<string>();
  const first: ListRow[] = [];
  for (const ref of path ?? []) {
    const node = byRef.get(ref);
    if (node === undefined || onPath.has(ref)) continue;
    onPath.add(ref);
    first.push(row(node, first.length + 1));
  }

  const rest = concepts
    .filter((node) => !onPath.has(node.ref))
    .map((node, index) => ({ node, index }))
    .sort((a, b) => b.node.depth - a.node.depth || a.index - b.index)
    .map(({ node }) => row(node, null));

  return [...first, ...rest];
}
