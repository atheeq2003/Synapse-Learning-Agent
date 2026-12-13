import { describe, expect, it } from "vitest";

import type { MapEvent } from "@/lib/map/events";
import {
  type Action,
  INITIAL_STATE,
  type MapState,
  drawableEdges,
  reduce,
  rootRef,
} from "@/lib/map/reducer";

const node = (ref: string, depth = 1): MapEvent => ({
  type: "map.node",
  v: 1,
  ref,
  name: ref.toUpperCase(),
  description: `about ${ref}`,
  depth,
});
const edge = (src: string, dst: string): MapEvent => ({
  type: "map.edge",
  v: 1,
  src,
  dst,
  edge_type: "prerequisite_of",
});
const done: MapEvent = {
  type: "map.done",
  v: 1,
  base_map_id: "00000000-0000-4000-8000-000000000000",
  nodes: 2,
  edges: 1,
  dropped_edges: [],
};

function run(actions: Action[], from: MapState = INITIAL_STATE): MapState {
  return actions.reduce(reduce, from);
}
const ev = (event: MapEvent, snapshot = false): Action => ({
  kind: "event",
  event,
  delivery: { snapshot },
});

describe("map reducer", () => {
  it("adds nodes in arrival order and makes the first one the root", () => {
    const state = run([ev(node("root", 0)), ev(node("a")), ev(node("b"))]);
    expect(state.nodes.map((n) => n.ref)).toEqual(["root", "a", "b"]);
    expect(rootRef(state)).toBe("root");
    expect(state.status).toBe("building");
  });

  it("ignores a node it already has, so a resume never adds it twice", () => {
    const once = run([ev(node("root", 0)), ev(node("a"))]);
    const again = reduce(once, ev(node("a")));
    expect(again).toBe(once);
  });

  it("ignores a repeated or self-pointing edge", () => {
    const state = run([ev(edge("a", "root")), ev(edge("a", "root")), ev(edge("a", "a"))]);
    expect(state.edges).toEqual([{ id: "a>root", src: "a", dst: "root" }]);
  });

  it("draws only edges whose ends are both on the map", () => {
    const state = run([ev(node("root", 0)), ev(edge("a", "root")), ev(node("a"))]);
    expect(drawableEdges(state)).toHaveLength(1);
    expect(drawableEdges(run([ev(node("root", 0)), ev(edge("a", "root"))]))).toHaveLength(0);
  });

  it("clears nodes and edges on reset and marks what follows as a snapshot", () => {
    const live = run([ev(node("root", 0)), ev(node("a")), ev(edge("a", "root"))]);
    const state = run([ev({ type: "map.reset", v: 1 }), ev(node("root", 0), true)], live);
    expect(state.nodes.map((n) => n.ref)).toEqual(["root"]);
    expect(state.edges).toEqual([]);
    expect(state.source).toBe("snapshot");
  });

  it("remembers whether the first node came from the stored map", () => {
    expect(run([ev(node("root", 0), true)]).source).toBe("snapshot");
    expect(run([ev(node("root", 0), false)]).source).toBe("live");
  });

  it("finishes on map.done and ignores later frames", () => {
    const state = run([ev(node("root", 0)), ev(done), ev(node("late"))]);
    expect(state.status).toBe("done");
    expect(state.nodes).toHaveLength(1);
  });

  it("fails on map.failed and keeps the nodes shown", () => {
    const state = run([
      ev(node("root", 0)),
      ev({ type: "map.failed", v: 1, code: "generation_failed" }),
    ]);
    expect(state.status).toBe("failed");
    expect(state.failure).toBe("generation_failed");
    expect(state.nodes).toHaveLength(1);
  });

  it("a reset after a failure reopens the map", () => {
    const failed = run([ev({ type: "map.failed", v: 1, code: "lease_lost" })]);
    expect(run([ev({ type: "map.reset", v: 1 })], failed).status).toBe("building");
  });

  it("gives up with connection_lost unless the map is already done", () => {
    const state = run([ev(node("root", 0)), { kind: "connection_lost" }]);
    expect(state.failure).toBe("connection_lost");
    const finished = run([ev(done), { kind: "connection_lost" }]);
    expect(finished.status).toBe("done");
  });

  it("restart starts from nothing", () => {
    const state = run([ev(node("root", 0)), { kind: "restart" }]);
    expect(state).toEqual(INITIAL_STATE);
  });

  it("leaves progress events alone", () => {
    const base = run([ev(node("root", 0))]);
    expect(reduce(base, ev({ type: "map.progress", v: 1, nodes: 5, edges: 4 }))).toBe(base);
  });
});

describe("the personal view", () => {
  const states: MapEvent = {
    type: "map.states",
    v: 1,
    nodes: [
      { ref: "root", concept_id: "00000000-0000-4000-8000-000000000001", state: "unknown", visible: true, revealable: false, misconception: false, score: null },
      { ref: "a", concept_id: "00000000-0000-4000-8000-000000000002", state: "learned", visible: false, revealable: true, misconception: false, score: null },
    ],
    known_hidden: 1,
  };
  const path: MapEvent = { type: "map.path", v: 1, order: ["b"] };

  it("keeps the states, the path and the hidden count exactly as sent", () => {
    const state = run([ev(node("root", 0)), ev(node("a")), ev(node("b")), ev(states), ev(path), ev(done)]);
    expect(state.knowledge).toEqual({
      root: { conceptId: "00000000-0000-4000-8000-000000000001", state: "unknown", visible: true, revealable: false, misconception: false, score: null },
      a: { conceptId: "00000000-0000-4000-8000-000000000002", state: "learned", visible: false, revealable: true, misconception: false, score: null },
    });
    expect(state.path).toEqual(["b"]);
    expect(state.knownHidden).toBe(1);
    expect(state.status).toBe("done");
  });

  it("has no path and no states until the API sends them", () => {
    const state = run([ev(node("root", 0))]);
    expect(state.path).toBeNull();
    expect(state.knowledge).toEqual({});
    expect(state.knownHidden).toBe(0);
  });

  it("an empty path is kept as an empty path, not as no path", () => {
    expect(run([ev({ type: "map.path", v: 1, order: [] })]).path).toEqual([]);
  });

  it("a reset drops them with the nodes", () => {
    const state = run([ev(node("root", 0)), ev(states), ev(path), ev({ type: "map.reset", v: 1 })]);
    expect(state.knowledge).toEqual({});
    expect(state.path).toBeNull();
    expect(state.knownHidden).toBe(0);
  });

  it("ignores them once the map has finished", () => {
    const state = run([ev(node("root", 0)), ev(done), ev(states), ev(path)]);
    expect(state.path).toBeNull();
  });
});

describe("map reducer: children of a finished map", () => {
  it("adds a child to a done map without changing its status, once", () => {
    let state = reduce(INITIAL_STATE, { kind: "event", event: node("root", 0) });
    state = reduce(state, { kind: "event", event: { type: "map.done", v: 1, base_map_id: "m", nodes: 1, edges: 0, dropped_edges: [] } as MapEvent });
    expect(state.status).toBe("done");

    const child = { type: "map.node", v: 1, ref: "deep", name: "DEEP", description: "about deep", depth: 3 } as const;
    state = reduce(state, { kind: "added", event: child });
    state = reduce(state, { kind: "added", event: child });
    state = reduce(state, { kind: "added", event: { type: "map.edge", v: 1, src: "deep", dst: "root", edge_type: "prerequisite_of" } });
    state = reduce(state, { kind: "added", event: { type: "map.edge", v: 1, src: "deep", dst: "root", edge_type: "prerequisite_of" } });

    expect(state.status).toBe("done");
    expect(state.nodes.map((n) => n.ref)).toEqual(["root", "deep"]);
    expect(drawableEdges(state).map((e) => e.id)).toEqual(["deep>root"]);
  });
});
