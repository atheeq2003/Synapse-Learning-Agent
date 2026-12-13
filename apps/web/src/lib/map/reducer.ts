// Folds map stream events into what the canvas draws. Pure: no clock, no DOM, no randomness.
// It holds only what the stream sent. State, the path and pruning are decided by the API and
// arrive as `map.states` and `map.path`; nothing here computes them.
import type { FailureReason, MapEdgeEvent, MapEvent, MapNodeEvent } from "@/lib/map/events";
import type { ConceptState } from "@/lib/states";

export type MapNodeView = {
  ref: string;
  name: string;
  description: string;
  depth: number;
};

export type MapEdgeView = { id: string; src: string; dst: string };

/** What the API says about one node for this learner: its state, and whether it is shown. */
export type NodeKnowledge = {
  /** The shared concept the node stands for; what the learner's actions send. */
  conceptId: string;
  state: ConceptState;
  visible: boolean;
  revealable: boolean;
  /** An open misconception flag on the concept (the API sends it only when one is open). */
  misconception?: boolean;
  /** The learner's score, when the API sent one to show. */
  score?: number | null;
};

export type MapStatus = "building" | "done" | "failed";

/** `live`: nodes came from a running build; `snapshot`: from the stored map (a cached map). */
export type MapSource = "live" | "snapshot";

export type MapState = {
  nodes: readonly MapNodeView[];
  edges: readonly MapEdgeView[];
  /** By node ref. Empty until the API sends `map.states` (after the map is stored). */
  knowledge: Readonly<Record<string, NodeKnowledge>>;
  /** Refs in study order, prerequisites first, as the API sent them. Null until `map.path`. */
  path: readonly string[] | null;
  /** How many Known concepts the learner can reveal. */
  knownHidden: number;
  status: MapStatus;
  source: MapSource | null;
  failure: FailureReason | null;
};

export const INITIAL_STATE: MapState = {
  nodes: [],
  edges: [],
  knowledge: {},
  path: null,
  knownHidden: 0,
  status: "building",
  source: null,
  failure: null,
};

export type Delivery = {
  /** True for frames that carry no SSE `id`: the stored map the API sends from Postgres. */
  snapshot?: boolean;
};

export type Action =
  | { kind: "event"; event: MapEvent; delivery?: Delivery }
  /** Children of a finished map that the learner asked for (More depth) as they stream in. */
  | { kind: "added"; event: MapNodeEvent | MapEdgeEvent }
  | { kind: "restart" }
  | { kind: "connection_lost" };

export function edgeId(src: string, dst: string): string {
  return `${src}>${dst}`;
}

/** The topic root: the first node a build sends. */
export function rootRef(state: MapState): string | null {
  return state.nodes[0]?.ref ?? null;
}

export function reduce(state: MapState, action: Action): MapState {
  switch (action.kind) {
    case "restart":
      return INITIAL_STATE;
    case "connection_lost":
      return state.status === "done" ? state : { ...state, status: "failed", failure: "connection_lost" };
    case "event":
      return apply(state, action.event, action.delivery);
    case "added":
      return added(state, action.event);
  }
}

/** Adds one child of an extension to a map that is already done. The map keeps its status: the
 * learner's view is read again once the extension ends. */
function added(state: MapState, event: MapNodeEvent | MapEdgeEvent): MapState {
  if (event.type === "map.node") {
    if (state.nodes.some((node) => node.ref === event.ref)) return state;
    const node: MapNodeView = {
      ref: event.ref,
      name: event.name,
      description: event.description,
      depth: event.depth,
    };
    return { ...state, nodes: [...state.nodes, node] };
  }
  const id = edgeId(event.src, event.dst);
  if (event.src === event.dst || state.edges.some((edge) => edge.id === id)) return state;
  return { ...state, edges: [...state.edges, { id, src: event.src, dst: event.dst }] };
}

function apply(state: MapState, event: MapEvent, delivery?: Delivery): MapState {
  // A finished or failed map ignores late frames; only a restart reopens it.
  if (state.status !== "building" && event.type !== "map.reset") return state;
  switch (event.type) {
    case "map.node": {
      if (state.nodes.some((node) => node.ref === event.ref)) return state;
      const node: MapNodeView = {
        ref: event.ref,
        name: event.name,
        description: event.description,
        depth: event.depth,
      };
      return {
        ...state,
        nodes: [...state.nodes, node],
        source: state.source ?? (delivery?.snapshot ? "snapshot" : "live"),
      };
    }
    case "map.edge": {
      const id = edgeId(event.src, event.dst);
      if (event.src === event.dst || state.edges.some((edge) => edge.id === id)) return state;
      return { ...state, edges: [...state.edges, { id, src: event.src, dst: event.dst }] };
    }
    case "map.reset":
      // A snapshot of the stored map follows: drop live nodes first so refs never mix.
      return { ...INITIAL_STATE, source: "snapshot" };
    case "map.done":
      return { ...state, status: "done" };
    case "map.failed":
      return { ...state, status: "failed", failure: event.code };
    case "map.states":
      return {
        ...state,
        knowledge: Object.fromEntries(
          event.nodes.map((node) => [
            node.ref,
            {
              conceptId: node.concept_id,
              state: node.state,
              visible: node.visible,
              revealable: node.revealable,
              misconception: node.misconception,
              score: node.score,
            },
          ]),
        ),
        knownHidden: event.known_hidden,
      };
    case "map.path":
      return { ...state, path: event.order };
    case "map.progress":
      // Counts are derived from the nodes shown.
      return state;
  }
}

/** Edges whose two ends are both on the map (a stream may name a node before it arrives). */
export function drawableEdges(state: MapState): MapEdgeView[] {
  const refs = new Set(state.nodes.map((node) => node.ref));
  return state.edges.filter((edge) => refs.has(edge.src) && refs.has(edge.dst));
}
