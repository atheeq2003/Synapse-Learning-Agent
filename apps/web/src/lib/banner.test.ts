import { describe, expect, test } from "vitest";

import {
  BANNER_ORDER,
  type BannerKind,
  bannerText,
  isDismissible,
  pickBanner,
  resetTimeText,
} from "./banner";

describe("banner priority", () => {
  test("shows nothing when no condition is true", () => {
    expect(pickBanner({})).toBeNull();
    expect(pickBanner({ breaker: false, budget_spent: false })).toBeNull();
  });

  test("order is demo > circuit breaker > budget spent > reduced mode > reconnecting", () => {
    expect(BANNER_ORDER).toEqual(["demo", "breaker", "budget_spent", "reduced", "reconnecting"]);
  });

  test("with every condition true, each kind wins over the ones below it", () => {
    const all: Record<BannerKind, boolean> = {
      demo: true,
      breaker: true,
      budget_spent: true,
      reduced: true,
      reconnecting: true,
    };
    const remaining = { ...all };
    for (const kind of BANNER_ORDER) {
      expect(pickBanner(remaining)).toBe(kind);
      remaining[kind] = false;
    }
    expect(pickBanner(remaining)).toBeNull();
  });

  test("the breaker beats a spent budget", () => {
    expect(pickBanner({ breaker: true, budget_spent: true })).toBe("breaker");
    expect(pickBanner({ budget_spent: true, reconnecting: true })).toBe("budget_spent");
  });
});

describe("banner details", () => {
  test("demo and the breaker cannot be dismissed", () => {
    expect(isDismissible("demo")).toBe(false);
    expect(isDismissible("breaker")).toBe(false);
    expect(isDismissible("budget_spent")).toBe(true);
    expect(isDismissible("reduced")).toBe(true);
    expect(isDismissible("reconnecting")).toBe(true);
  });

  test("the breaker text names the reset time in UTC", () => {
    expect(resetTimeText("2026-12-04T00:00:00Z")).toBe("00:00 UTC");
    expect(bannerText("breaker", "2026-12-04T00:00:00Z")).toContain("back at 00:00 UTC");
    expect(bannerText("breaker")).not.toContain("back at");
    expect(resetTimeText("nonsense")).toBe("tomorrow");
  });

  test("no banner text has an exclamation mark", () => {
    for (const kind of BANNER_ORDER) expect(bannerText(kind, "2026-12-04T00:00:00Z")).not.toMatch(/!/);
  });
});
