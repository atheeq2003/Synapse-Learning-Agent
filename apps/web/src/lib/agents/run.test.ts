import { describe, expect, test } from "vitest";

import { UNROUTABLE_TEXT } from "./copy";
import { type RunEvent, type RunView, initialView, lostView, parseRunEvent, reduceRun } from "./run";

const RUN = "99999999-9999-4999-8999-999999999999";

function fold(events: RunEvent[], start: RunView = initialView(RUN)): RunView {
  return events.reduce(reduceRun, start);
}

describe("reduceRun", () => {
  test("a streaming run shows its route, one line per turn and tool, and no answer yet", () => {
    const view = fold([
      { type: "agent.route", route: ["map", "tutor"] },
      { type: "agent.step", specialist: "map", step: 1 },
      { type: "agent.tool", specialist: "map", step: 1, tool: "read_base_map" },
    ]);
    expect(view.route).toEqual(["map", "tutor"]);
    expect(view.steps).toEqual(["Exploring the topic…", "Looking at your map…"]);
    expect(view.answer).toBeNull();
    expect(view.stop).toBeNull();
  });

  test("a finished answer is a result, not partial", () => {
    const view = fold([{ type: "agent.result", specialist: "tutor", text: "A loop repeats." }]);
    expect(view.answer).toEqual({ text: "A loop repeats.", partial: false });
  });

  test("a partial answer is kept as partial", () => {
    const view = fold([{ type: "agent.partial", specialist: "map", text: "Half of it." }]);
    expect(view.answer).toEqual({ text: "Half of it.", partial: true });
  });

  test("a stop carries its reason in words", () => {
    const view = fold([
      { type: "agent.stopped", stop_reason: "budget", cancelled: false, steps: 2, message: null },
    ]);
    expect(view.stop).toEqual({
      reason: "budget",
      cancelled: false,
      text: "Stopped: your budget for this month is spent.",
    });
  });

  test("a learner's cancel is a stop in words, not a failure", () => {
    const view = fold([
      { type: "agent.stopped", stop_reason: "done", cancelled: true, steps: 1, message: null },
    ]);
    expect(view.stop?.text).toBe("Stopped: you cancelled.");
  });

  test("an unroutable run stops with the plain sentence and no route steps", () => {
    const view = fold([
      { type: "agent.route", route: [] },
      { type: "agent.stopped", stop_reason: "unroutable", cancelled: false, steps: 0, message: null },
    ]);
    expect(view.stop?.text).toBe(UNROUTABLE_TEXT);
    expect(view.steps).toEqual([]);
  });

  test("nothing after the stop changes the view", () => {
    const stopped = fold([
      { type: "agent.stopped", stop_reason: "done", cancelled: false, steps: 1, message: null },
    ]);
    const after = reduceRun(stopped, { type: "agent.result", specialist: "map", text: "late" });
    expect(after).toBe(stopped);
  });

  test("a lost connection is recorded without touching the steps", () => {
    const view = lostView(fold([{ type: "agent.step", specialist: "map", step: 1 }]));
    expect(view.lost).toBe(true);
    expect(view.steps).toHaveLength(1);
  });
});

describe("parseRunEvent", () => {
  test("reads each event the stream sends", () => {
    expect(parseRunEvent(JSON.stringify({ v: 1, type: "agent.route", route: ["plan" ] }))).toEqual({
      type: "agent.route",
      route: ["plan"],
    });
    expect(
      parseRunEvent(
        JSON.stringify({ v: 1, type: "agent.stopped", stop_reason: "max_steps", cancelled: false, steps: 8, message: null }),
      ),
    ).toEqual({ type: "agent.stopped", stop_reason: "max_steps", cancelled: false, steps: 8, message: null });
  });

  test("drops a line that is not JSON, has no version, or has the wrong shape", () => {
    expect(parseRunEvent("not json")).toBeNull();
    expect(parseRunEvent(JSON.stringify({ type: "agent.result", specialist: "map", text: "x" }))).toBeNull();
    expect(parseRunEvent(JSON.stringify({ v: 2, type: "agent.result", specialist: "map", text: "x" }))).toBeNull();
    expect(parseRunEvent(JSON.stringify({ v: 1, type: "agent.step", specialist: "map" }))).toBeNull();
    expect(parseRunEvent(JSON.stringify({ v: 1, type: "agent.unknown" }))).toBeNull();
    expect(parseRunEvent("null")).toBeNull();
  });
});
