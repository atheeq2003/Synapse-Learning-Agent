import { describe, expect, test } from "vitest";

import type { ProbeOut } from "@/lib/api";
import { INITIAL_STATE, type MapState } from "@/lib/map/reducer";
import {
  OFFER_PREPARING,
  OFFER_READY,
  currentItem,
  offerText,
  refsOf,
  settledBetween,
  shrinkTargets,
  unfoldOrder,
} from "@/lib/probe/probe";

type Item = ProbeOut["items"][number];
const question = (id: string) => ({ id, level: "apply" as const, kind: "mcq" as const, stem: "Q?", options: ["a", "b"] });
const item = (concept: string, over: Partial<Item> = {}): Item => ({
  concept_id: concept,
  outcome: "pending",
  question: question(`q-${concept}`),
  inferred_concept_ids: [],
  opened_concept_ids: [],
  ...over,
});
const probe = (items: Item[]): ProbeOut => ({ id: "p1", topic_id: "t1", status: "active", items });

describe("offerText", () => {
  test("reads preparing, then the question, and nothing once active or taken", () => {
    expect(offerText("preparing")).toBe(OFFER_PREPARING);
    expect(offerText("ready")).toBe(OFFER_READY);
    expect(offerText("active")).toBeNull();
    expect(offerText("taken")).toBeNull();
    expect(OFFER_PREPARING).toBe("Preparing your 60-second check…");
    expect(OFFER_READY).toBe("Take a 60-second check to skip what you already know?");
  });
});

describe("currentItem", () => {
  test("is the first question still waiting", () => {
    const p = probe([item("a", { outcome: "passed", question: null }), item("b"), item("c")]);
    expect(currentItem(p)?.concept_id).toBe("b");
    expect(currentItem(probe([item("a", { outcome: "failed", question: null })]))).toBeUndefined();
  });
});

describe("settledBetween", () => {
  const before = probe([item("a"), item("b"), item("c")]);

  test("a pass proves its concept and what the API inferred", () => {
    const after = probe([
      item("a", { outcome: "passed", question: null, inferred_concept_ids: ["x", "y"] }),
      item("b", { outcome: "skipped", question: null }),
      item("c"),
    ]);
    expect(settledBetween(before, after)).toEqual({ proved: ["a", "x", "y"], opened: [] });
  });

  test("a fail opens what the API named and proves nothing", () => {
    const after = probe([item("a", { outcome: "failed", question: null, opened_concept_ids: ["x"] }), item("b"), item("c")]);
    expect(settledBetween(before, after)).toEqual({ proved: [], opened: ["x"] });
  });

  test("an answer already settled before is not reported twice", () => {
    const settled = probe([item("a", { outcome: "passed", question: null, inferred_concept_ids: ["x"] }), item("b"), item("c")]);
    expect(settledBetween(settled, settled)).toEqual({ proved: [], opened: [] });
  });
});

const known = (conceptId: string, visible = true) => ({ conceptId, state: "unknown" as const, visible, revealable: false });
const mapState = (over: Partial<MapState>): MapState => ({ ...INITIAL_STATE, ...over });

describe("refsOf", () => {
  test("maps concept ids to the refs of the visible nodes that stand for them", () => {
    const state = mapState({ knowledge: { loops: known("c1"), lists: known("c2"), hidden: known("c3", false) } });
    expect(refsOf(state, ["c1", "c3", "nope"])).toEqual(["loops"]);
  });
});

describe("shrinkTargets", () => {
  const edges = [
    { id: "a>b", src: "a", dst: "b" },
    { id: "b>c", src: "b", dst: "c" },
    { id: "c>root", src: "c", dst: "root" },
  ];

  test("each leaving node shrinks toward the first dependent that stays", () => {
    expect(shrinkTargets(["a", "b"], edges)).toEqual({ a: "c", b: "c" });
  });

  test("a node with no dependent left is left out", () => {
    expect(shrinkTargets(["root"], edges)).toEqual({});
  });

  test("survives a cycle", () => {
    const cyclic = [
      { id: "a>b", src: "a", dst: "b" },
      { id: "b>a", src: "b", dst: "a" },
    ];
    expect(shrinkTargets(["a", "b"], cyclic)).toEqual({});
  });
});

describe("unfoldOrder", () => {
  test("numbers the nodes in the order given", () => {
    expect(unfoldOrder(["x", "y", "z"])).toEqual({ x: 0, y: 1, z: 2 });
  });
});
