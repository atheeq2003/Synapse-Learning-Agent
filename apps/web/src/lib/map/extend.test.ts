import { describe, expect, it } from "vitest";

import { EXTEND_DEPTH, extendFailedText, extendFrame, extendStreamUrl } from "@/lib/map/extend";

describe("more depth", () => {
  it("asks for the instance's default depth, and the stream is the extension's own", () => {
    expect(EXTEND_DEPTH).toBe(2);
    expect(extendStreamUrl("t-1", "e-2", "https://api.example/")).toBe(
      "https://api.example/v1/topics/t-1/extensions/e-2/stream",
    );
  });

  it("turns children into adds and the end into done or failed, and ignores the rest", () => {
    const node = { type: "map.node", v: 1, ref: "a", name: "A", description: "", depth: 3 } as const;
    expect(extendFrame(node)).toEqual({ kind: "add", event: node });
    expect(extendFrame({ type: "map.done", v: 1, base_map_id: "m", nodes: 1, edges: 0, dropped_edges: [] } as never)).toEqual({ kind: "done" });
    expect(extendFrame({ type: "map.failed", v: 1, code: "breaker_open" } as never)).toEqual({ kind: "failed", code: "breaker_open" });
    expect(extendFrame({ type: "map.progress", v: 1, nodes: 1, edges: 0 } as never)).toEqual({ kind: "ignore" });
  });

  it("says why it failed in words, and never shows a code", () => {
    expect(extendFailedText("budget_exceeded")).toBe("This needs more budget than you have left this month.");
    expect(extendFailedText("something_new")).toBe("Going deeper did not work this time. Try again in a moment.");
  });
});
