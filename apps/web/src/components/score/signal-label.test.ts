import { describe, expect, test } from "vitest";

import type { ScoreEvent } from "@/lib/api";

import { effectText, signalLabel } from "./score-explainer";

describe("signalLabel", () => {
  test.each([
    ["self_report", true, "You said you know this"],
    ["self_report", false, "You said you don't know this"],
    ["check_answer", true, "Check question"],
    ["probe_answer", true, "Probe question"],
    ["inferred_pass", true, "Passed a concept that builds on it"],
    ["chat_signal", true, "Chat signal (weak)"],
    ["downstream_mistake", false, "Mistake on a concept that builds on it"],
    ["review", true, "Review"],
    ["quick_check", true, "Quick check"],
    ["explain_back", true, "Explain it back"],
  ] as const)("%s (passed %s) is named %j", (signal, passed, label) => {
    const event = { signal, passed } as Pick<ScoreEvent, "signal" | "passed">;
    expect(signalLabel(event)).toBe(label);
  });
});

describe("effectText", () => {
  test("always carries its sign, so colour is never the only signal", () => {
    expect(effectText({ effect: 0.12, raised: true })).toBe("+0.12");
    expect(effectText({ effect: -0.08, raised: false })).toBe("−0.08");
  });
});
