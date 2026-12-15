import { describe, expect, test } from "vitest";

import {
  CANCELLED_TEXT,
  UNROUTABLE_TEXT,
  nextStepText,
  ROUTE_LABELS,
  resetText,
  runsLeftText,
  startFailure,
  stopText,
  toolStep,
  specialistStep,
} from "./copy";

describe("route and step words", () => {
  test("a route is named in words, the planner as Plan", () => {
    expect(["map", "planner", "tutor"].map((name) => ROUTE_LABELS[name])).toEqual([
      "Map",
      "Plan",
      "Tutor",
    ]);
  });

  test("a tool is a plain line, and an unknown tool reads as a general lookup", () => {
    expect(toolStep("read_base_map")).toBe("Looking at your map…");
    expect(toolStep("some_new_tool")).toBe("Looking things up…");
  });

  test("a specialist's turn is a plain line, never its name", () => {
    expect(specialistStep("planner")).toBe("Building your plan…");
    expect(specialistStep("unknown")).toBe("Working on it…");
  });
});

describe("why a run ended early", () => {
  test("each stop reason has its sentence in plain words", () => {
    expect(stopText("max_steps", false)).toBe("Stopped at the step limit.");
    expect(stopText("budget", false)).toBe("Stopped: your budget for this month is spent.");
    expect(stopText("breaker_open", false)).toBe(
      "Stopped: Synapse has reached its spending limit for today.",
    );
    expect(stopText("repeat", false)).toBe("Stopped: it was repeating itself.");
    expect(stopText("deadline", false)).toBe("Stopped: it took longer than the time limit.");
    expect(stopText("refused", false)).toBe("Stopped: the result did not pass the checks.");
    expect(stopText("unroutable", false)).toBe(UNROUTABLE_TEXT);
  });

  test("a cancel the learner asked for reads as a cancel, whatever the reason", () => {
    expect(stopText("done", true)).toBe(CANCELLED_TEXT);
    expect(nextStepText("done", true)).toBeNull();
  });

  test("an unknown reason falls back to the error sentence", () => {
    expect(stopText("something_new", false)).toBe(
      "Stopped: something went wrong. Nothing was lost.",
    );
  });

  test("each early stop says what to do next, and a finished run says nothing", () => {
    expect(nextStepText("budget", false)).toBe("Add your own key, or self-host, to keep going.");
    expect(nextStepText("breaker_open", false)).toContain("Try again tomorrow.");
    expect(nextStepText("done", false)).toBeNull();
  });
});

describe("a run that could not start", () => {
  test("a spent budget names the two ways out", () => {
    const failure = startFailure("budget_exceeded");
    expect(failure.message).toBe("This month's budget would be exceeded. Nothing was started.");
    expect(failure.actions).toEqual(["Add your own key", "Self-host"]);
    expect(failure.dailyLimit).toBe(false);
  });

  test("an open breaker says cached maps still work", () => {
    const failure = startFailure("breaker_open");
    expect(failure.message).toContain("Cached maps still work.");
    expect(failure.dailyLimit).toBe(false);
  });

  test("the daily limit says when it resets and disables the box", () => {
    const failure = startFailure("agent_daily_limit", "2027-01-01T00:00:00Z");
    expect(failure.message).toBe("You've used today's agent runs. It resets at 00:00 UTC.");
    expect(failure.dailyLimit).toBe(true);
  });

  test("an unknown failure is a plain retry", () => {
    expect(startFailure("network_error")).toEqual({
      message: "The run could not start. Try again.",
      actions: [],
      dailyLimit: false,
    });
  });
});

describe("counts and reset times", () => {
  test("the runs left are shown as a count, and zero says so", () => {
    expect(runsLeftText(3, 10)).toBe("3 of 10 runs left today");
    expect(runsLeftText(0, 10)).toBe("No runs left today (10 a day)");
  });

  test("a reset time is UTC, and an unknown one falls back to midnight", () => {
    expect(resetText("2027-01-01T09:30:00Z")).toBe("It resets at 09:30 UTC");
    expect(resetText(null)).toBe("It resets at midnight UTC");
    expect(resetText("not a time")).toBe("It resets at midnight UTC");
  });
});
