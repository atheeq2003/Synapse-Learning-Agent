import { describe, expect, test } from "vitest";

import { ARRIVAL_MS, announcement, arrivalFor, progressText } from "@/lib/quick-check/quick-check";

describe("quick check words and motion", () => {
  test("only Learned and Fading arrive on the map", () => {
    expect(arrivalFor("learned")).toBe("learned");
    expect(arrivalFor("fading")).toBe("fading");
    expect(arrivalFor("learning")).toBeNull();
    expect(arrivalFor("unknown")).toBeNull();
  });

  test("the announcement names the concept, the state and the mastery", () => {
    expect(announcement("Gradient descent", "learned", 0.84)).toBe(
      "Gradient descent is now Learned, mastery 0.84",
    );
  });

  test("the announcement leaves out a mastery the state does not show", () => {
    expect(announcement("Gradient descent", "fading", 0.5)).toBe("Gradient descent is now Fading");
    expect(announcement("Gradient descent", "unknown", null)).toBe("Gradient descent is now Unknown");
  });

  test("progress reads as two of four", () => {
    expect(progressText(2, 4)).toBe("2 of 4");
  });

  test("the arrival outlasts the Learned motion: the ring (500 ms), then the glow (600 ms)", () => {
    expect(ARRIVAL_MS).toBeGreaterThanOrEqual(500 + 600);
  });
});
