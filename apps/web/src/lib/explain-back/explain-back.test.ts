import { describe, expect, test } from "vitest";

import {
  askAboutPoint,
  missedPoints,
  promptFor,
  refusalHint,
  wordCount,
  wordCountText,
} from "@/lib/explain-back/explain-back";

describe("explain it back words", () => {
  test("the prompt names the concept", () => {
    expect(promptFor("Chain rule")).toBe("Explain Chain rule in your own words, as if to a colleague.");
  });

  test("words are runs of non-blank characters", () => {
    expect(wordCount("  a  b\tc\n")).toBe(3);
    expect(wordCount("   ")).toBe(0);
    expect(wordCountText("entropy")).toBe("1 word");
    expect(wordCountText("entropy measures surprise")).toBe("3 words");
  });
});

describe("refusals", () => {
  test("blank text is refused with a hint", () => {
    expect(refusalHint("")).toMatch(/Write a sentence/);
    expect(refusalHint("   \n ")).toMatch(/Write a sentence/);
  });

  test("one word is refused with a hint", () => {
    expect(refusalHint("entropy")).toMatch(/Add a few more words/);
  });

  test("two words may be sent", () => {
    expect(refusalHint("entropy measures")).toBeNull();
  });

  test("text over the limit is refused", () => {
    expect(refusalHint("word ".repeat(500))).toMatch(/under 2,000 characters/);
  });
});

describe("the checklist", () => {
  test("only missed points are offered to the tutor", () => {
    const points = [
      { key_point_id: "a", text: "A", result: "covered" as const },
      { key_point_id: "b", text: "B", result: "missed" as const },
      { key_point_id: "c", text: "C", result: "misconception" as const },
    ];
    expect(missedPoints(points).map((p) => p.key_point_id)).toEqual(["b"]);
  });

  test("the tutor question names the concept and the point", () => {
    expect(askAboutPoint("Chain rule", "The inner derivative is taken at x.")).toBe(
      'I missed this point about Chain rule: "The inner derivative is taken at x.". Can you explain it?',
    );
  });
});
