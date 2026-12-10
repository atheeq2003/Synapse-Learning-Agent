import { describe, expect, it } from "vitest";

import { knownCountText, pathRefs, shownState } from "@/lib/map/personal";
import { INITIAL_STATE, type MapState } from "@/lib/map/reducer";

const n = (ref: string, depth = 1) => ({ ref, name: ref.toUpperCase(), description: "", depth });
const base: MapState = {
  ...INITIAL_STATE,
  status: "done",
  nodes: [n("root", 0), n("a"), n("b"), n("c", 2)],
  edges: [
    { id: "a>root", src: "a", dst: "root" },
    { id: "b>root", src: "b", dst: "root" },
    { id: "c>a", src: "c", dst: "a" },
  ],
  knowledge: {
    root: { conceptId: "00000000-0000-4000-8000-000000000001", state: "unknown", visible: true, revealable: false },
    a: { conceptId: "00000000-0000-4000-8000-000000000002", state: "unknown", visible: true, revealable: false },
    b: { conceptId: "00000000-0000-4000-8000-000000000003", state: "learned", visible: false, revealable: true },
    c: { conceptId: "00000000-0000-4000-8000-000000000004", state: "unknown", visible: false, revealable: false }, // deeper than the shown depth
  },
  path: ["a"],
  knownHidden: 1,
};

describe("shownState", () => {
  it("hides the nodes the API hid, and the edges that touch them", () => {
    const shown = shownState(base, false);
    expect(shown.nodes.map((x) => x.ref)).toEqual(["root", "a"]);
    expect(shown.edges.map((e) => e.id)).toEqual(["a>root"]);
  });

  it("Reveal brings back Known concepts only, not the ones cut by depth", () => {
    const shown = shownState(base, true);
    expect(shown.nodes.map((x) => x.ref)).toEqual(["root", "a", "b"]);
    expect(shown.edges.map((e) => e.id)).toEqual(["a>root", "b>root"]);
  });

  it("Reveal leaves a Known concept alone when the shown depth hid it", () => {
    const deep: MapState = {
      ...base,
      nodes: [...base.nodes, n("d", 3)],
      knowledge: { ...base.knowledge, d: { conceptId: "00000000-0000-4000-8000-000000000006", state: "learned", visible: false, revealable: false } },
    };
    expect(shownState(deep, true).nodes.map((x) => x.ref)).toEqual(["root", "a", "b"]);
  });

  it("shows every node before the API has sent states", () => {
    const early = { ...base, knowledge: {} };
    expect(shownState(early, false)).toBe(early);
  });
});

describe("pathRefs", () => {
  it("gives the path only once the map is stored", () => {
    expect(pathRefs(base)).toEqual(["a"]);
    expect(pathRefs({ ...base, status: "building" })).toBeNull();
    expect(pathRefs({ ...base, path: null })).toBeNull();
  });
});

describe("knownCountText", () => {
  it("counts in the singular and plural", () => {
    expect(knownCountText(1, false)).toBe("1 known concept hidden");
    expect(knownCountText(6, true)).toBe("6 known concepts shown");
  });
});
