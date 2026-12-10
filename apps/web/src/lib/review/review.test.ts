import { describe, expect, test } from "vitest";

import {
  dueHeadline,
  gradingNote,
  lastReviewedText,
  nothingDueText,
  readyLaterText,
  stateChangeText,
} from "./review";

describe("review words", () => {
  test("the headline names the cap only when the backlog is bigger than it", () => {
    expect(dueHeadline(47, 20)).toBe("47 due. This session covers the 20 most overdue.");
    expect(dueHeadline(20, 20)).toBe("20 reviews due.");
    expect(dueHeadline(1, 20)).toBe("1 review due.");
  });

  test("last reviewed reads days, singular and today", () => {
    expect(lastReviewedText(12)).toBe("Last reviewed 12 days ago");
    expect(lastReviewedText(1)).toBe("Last reviewed 1 day ago");
    expect(lastReviewedText(0)).toBe("Last reviewed today");
  });

  test("nothing due names the next weekday, or says nothing is scheduled", () => {
    expect(nothingDueText(null)).toBe("Nothing due.");
    expect(nothingDueText("2026-12-15T10:00:00Z")).toMatch(/^Nothing due\. Next review \w+\.$/);
  });

  test("the grading note names the reset day only when grading is refused by a budget", () => {
    expect(gradingNote(true, null)).toBeNull();
    expect(gradingNote(false, "2027-01-01")).toMatch(
      /^Written answers come back when your budget resets on .*2027\.$/,
    );
    expect(gradingNote(false, null)).toBe("Written answers are not available on this instance right now.");
  });

  test("ready later counts reviews with the right plural", () => {
    expect(readyLaterText(1)).toBe("1 review will be ready later.");
    expect(readyLaterText(3)).toBe("3 reviews will be ready later.");
  });

  test("a state change reads concept, then the two states", () => {
    expect(stateChangeText("Vanishing gradients", "fading", "learned")).toBe(
      "Vanishing gradients: Fading → Learned",
    );
  });
});
