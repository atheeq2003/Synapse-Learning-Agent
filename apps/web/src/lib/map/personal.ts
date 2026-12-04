// What to draw of a stored map for this learner. It only applies flags the API sent
// (`map.states`, `map.path`); it decides nothing about state, order or pruning.
import type { MapState } from "@/lib/map/reducer";

/**
 * The map without the nodes the API hid. `reveal` shows the hidden Known concepts again; a node
 * hidden for any other reason (beyond the shown depth) stays hidden. Before `map.states` arrives
 * every node is shown.
 */
export function shownState(state: MapState, reveal: boolean): MapState {
  if (Object.keys(state.knowledge).length === 0) return state;
  const shown = (ref: string) => {
    const known = state.knowledge[ref];
    return known === undefined || known.visible || (reveal && known.state === "known");
  };
  return {
    ...state,
    nodes: state.nodes.filter((node) => shown(node.ref)),
    edges: state.edges.filter((edge) => shown(edge.src) && shown(edge.dst)),
  };
}

/** The path, once the API has sent it and the map is stored; null before. */
export function pathRefs(state: MapState): readonly string[] | null {
  return state.status === "done" ? state.path : null;
}

/** "6 known concepts hidden" / "6 known concepts shown". */
export function knownCountText(count: number, revealed: boolean): string {
  return `${count} known concept${count === 1 ? "" : "s"} ${revealed ? "shown" : "hidden"}`;
}

/** Milliseconds between one path step lighting up and the next (UX-DR12). */
export const PATH_STEP_MS = 80;
