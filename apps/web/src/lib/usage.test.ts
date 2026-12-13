import { describe, expect, test } from "vitest";

import { dollars, reducedNote, resetText, usageLine } from "@/lib/usage";

describe("usage wording", () => {
  test("money in cents; spend rounds up, the limit to the nearest cent", () => {
    expect(dollars(310_000)).toBe("$0.31");
    expect(dollars(500_000)).toBe("$0.50");
    expect(dollars(1, "up")).toBe("$0.01");
    expect(dollars(0, "up")).toBe("$0.00");
    expect(dollars(499_999, "up")).toBe("$0.50");
  });

  test("the reset day is the same in every time zone", () => {
    expect(resetText("2027-01-01")).toBe("1 Jan");
    expect(resetText("2026-12-01")).toBe("1 Dec");
  });

  test("the whole line", () => {
    expect(
      usageLine({ used_micro_usd: 310_000, limit_micro_usd: 500_000, resets_on: "2027-01-01" }),
    ).toBe("$0.31 of $0.50 used · resets 1 Jan");
  });

  test("reduced mode names the day it lasts until", () => {
    expect(reducedNote("2027-01-01")).toBe("Shorter answers on a smaller model until 1 Jan.");
  });
});
