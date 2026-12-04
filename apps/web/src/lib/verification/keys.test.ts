import { describe, expect, it } from "vitest";

import { canSubmit, confidenceForKey, optionForKey } from "@/lib/verification/keys";

describe("optionForKey", () => {
  it("maps 1-4 to the options that exist", () => {
    expect(optionForKey("1", 3)).toBe(0);
    expect(optionForKey("3", 3)).toBe(2);
    expect(optionForKey("4", 3)).toBeNull();
    expect(optionForKey("5", 4)).toBeNull();
    expect(optionForKey("a", 4)).toBeNull();
  });
});

describe("confidenceForKey", () => {
  it("maps S and G in either case", () => {
    expect(confidenceForKey("s")).toBe("sure");
    expect(confidenceForKey("S")).toBe("sure");
    expect(confidenceForKey("g")).toBe("guessing");
    expect(confidenceForKey("x")).toBeNull();
  });
});

describe("canSubmit", () => {
  it("needs both an answer and a confidence", () => {
    expect(canSubmit({ index: 1, text: "" }, "mcq", null)).toBe(false);
    expect(canSubmit({ index: null, text: "" }, "mcq", "sure")).toBe(false);
    expect(canSubmit({ index: 0, text: "" }, "mcq", "guessing")).toBe(true);
    expect(canSubmit({ index: null, text: "  " }, "free_text", "sure")).toBe(false);
    expect(canSubmit({ index: null, text: "words" }, "free_text", "sure")).toBe(true);
  });
});
