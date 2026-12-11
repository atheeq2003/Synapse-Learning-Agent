import { describe, expect, test } from "vitest";

import { NARROW_QUERY, listRows } from "@/lib/map/list";
import { INITIAL_STATE, type MapNodeView, type MapState } from "@/lib/map/reducer";

const node = (ref: string, depth: number): MapNodeView => ({ ref, name: `Concept ${ref}`, description: "", depth });
const stateOf = (nodes: MapNodeView[]): MapState => ({ ...INITIAL_STATE, nodes, status: "done", source: "live" });

describe("listRows", () => {
  test("the path comes first in path order with step numbers, then the rest by rank", () => {
    // Root is ref "root" (the first node). Deeper nodes rank first among the rest.
    const state = stateOf([node("root", 0), node("a", 1), node("b", 1), node("c", 2), node("d", 3), node("e", 2)]);
    const rows = listRows(state, ["c", "a"]);
    expect(rows.map((row) => [row.node.ref, row.step])).toEqual([
      ["c", 1],
      ["a", 2],
      ["d", null],
      ["e", null],
      ["b", null],
    ]);
  });

  test("ties in depth keep the stored order", () => {
    const state = stateOf([node("root", 0), node("x", 2), node("y", 2), node("z", 2)]);
    expect(listRows(state, null).map((row) => row.node.ref)).toEqual(["x", "y", "z"]);
  });

  test("the topic root is not a row", () => {
    const state = stateOf([node("root", 0), node("a", 1)]);
    expect(listRows(state, ["a"]).map((row) => row.node.ref)).toEqual(["a"]);
  });

  test("a path before the map is stored is ignored: everything ranks by depth", () => {
    const state = stateOf([node("root", 0), node("a", 1), node("b", 2)]);
    expect(listRows(state, null).map((row) => [row.node.ref, row.step])).toEqual([
      ["b", null],
      ["a", null],
    ]);
  });

  test("path refs that are not shown are skipped, and a repeated ref is listed once", () => {
    const state = stateOf([node("root", 0), node("a", 1)]);
    expect(listRows(state, ["gone", "a", "a"]).map((row) => [row.node.ref, row.step])).toEqual([["a", 1]]);
  });

  test("each row carries its knowledge from the state", () => {
    const state: MapState = {
      ...stateOf([node("root", 0), node("a", 1)]),
      knowledge: { a: { conceptId: "c-a", state: "fading", visible: true, revealable: false, score: 0.4 } },
    };
    expect(listRows(state, ["a"])[0]?.knowledge?.state).toBe("fading");
  });

  test("the narrow-screen query is below 768 px", () => {
    expect(NARROW_QUERY).toBe("(max-width: 767px)");
  });
});
