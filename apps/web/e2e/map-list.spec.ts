import AxeBuilder from "@axe-core/playwright";
import type { Locator, Page } from "@playwright/test";

import { cors, expect, test } from "./fixtures";
import { type Frame, STREAM, TOPIC, body, conceptId, edge, node, sse } from "./map-stubs";

// The list view: the same concepts, states and actions as the canvas, in path order, then the rest
// by rank. The API is stubbed; the page's behaviour is under test, not the model.

const BASE_MAP = "22222222-2222-4222-8222-222222222222";

/**
 * Five concepts. The path is c, a, b; d is not on it, so it comes after the path. d is already
 * learned, so its state shows on both views.
 */
function listFrames(): Frame[] {
  return [
    { id: "1-0", event: node("root", 0) },
    { id: "2-0", event: node("a", 1) },
    { id: "3-0", event: node("b", 1) },
    { id: "4-0", event: node("c", 2) },
    { id: "5-0", event: node("d", 2) },
    { id: "6-0", event: edge("a", "root") },
    { id: "7-0", event: edge("b", "root") },
    { id: "8-0", event: edge("c", "a") },
    { id: "9-0", event: edge("d", "b") },
    {
      event: {
        type: "map.states",
        nodes: ["root", "a", "b", "c", "d"].map((ref) => ({
          ref,
          concept_id: conceptId(ref),
          state: ref === "d" ? "learned" : "unknown",
          visible: true,
          revealable: false,
        })),
        known_hidden: 0,
      },
    },
    { event: { type: "map.path", order: ["c", "a", "b"] } },
    { id: "10-0", event: { type: "map.done", base_map_id: BASE_MAP, nodes: 5, edges: 4, dropped_edges: [] } },
  ];
}

/** A map that built only its root: nothing to list. */
function rootOnlyFrames(): Frame[] {
  return [
    { id: "1-0", event: node("root", 0) },
    { id: "2-0", event: { type: "map.done", base_map_id: BASE_MAP, nodes: 1, edges: 0, dropped_edges: [] } },
  ];
}

/** A map whose build stopped after its first concept. */
function failedFrames(): Frame[] {
  return [
    { id: "1-0", event: node("root", 0) },
    { id: "2-0", event: node("a", 1) },
    { id: "3-0", event: { type: "map.failed", code: "generation_failed" } },
  ];
}

async function openTopic(page: Page, frames: Frame[]) {
  await page.route(STREAM, (route) => sse(route, body(frames)));
  await page.goto(`/topics/${TOPIC}`);
}

const rows = (page: Page) => page.getByTestId("list-row");
const concepts = (page: Page) => page.getByTestId("concept-node");

/** Presses Tab until `target` has focus. Fails if it is not reached within `limit` presses. */
async function tabTo(page: Page, target: Locator, limit = 15) {
  for (let press = 0; press < limit; press++) {
    if (await target.evaluate((el) => el === document.activeElement)) return;
    await page.keyboard.press("Tab");
  }
  await expect(target).toBeFocused();
}

test.describe("the list view, happy path", () => {
  test("lists the canvas's concepts in path order with step numbers, then the rest", async ({ page }) => {
    await openTopic(page, listFrames());
    await expect(page.getByTestId("map-toolbar")).toContainText("5 concepts");
    await expect(concepts(page)).toHaveCount(4);

    await page.getByTestId("map-view-list").click();
    await expect(page.getByTestId("map-list")).toBeVisible();
    await expect(rows(page)).toHaveCount(4);

    // c, a, b on the path with steps 1 to 3; d is not on the path and has no step.
    await expect(rows(page).nth(0)).toContainText("Concept c");
    await expect(rows(page).nth(0).getByTestId("list-step")).toContainText("Step 1");
    await expect(rows(page).nth(0).getByTestId("list-step")).toContainText("start here");
    await expect(rows(page).nth(1).getByTestId("list-step")).toContainText("Step 2");
    await expect(rows(page).nth(2).getByTestId("list-step")).toContainText("Step 3");
    await expect(rows(page).nth(3)).toContainText("Concept d");
    await expect(rows(page).nth(3).getByTestId("list-step")).toHaveCount(0);

    // Indented by depth: c sits deeper than a.
    const indent = (row: Locator) => row.evaluate((el) => getComputedStyle(el).marginLeft);
    expect(await indent(rows(page).nth(0))).toBe("20px");
    expect(await indent(rows(page).nth(1))).toBe("0px");

    // The state shows on the row, as it does on the canvas node.
    await expect(rows(page).nth(3)).toHaveAttribute("data-knowledge", "learned");
  });

  test("the canvas shows the same concepts and states as the list", async ({ page }) => {
    await openTopic(page, listFrames());
    await page.getByTestId("map-view-list").click();
    await expect(rows(page)).toHaveCount(4);

    await page.getByTestId("map-view-map").click();
    await expect(page.getByTestId("map-canvas")).toBeVisible();
    await expect(concepts(page)).toHaveCount(4);
    for (const name of ["Concept a", "Concept b", "Concept c", "Concept d"]) {
      await expect(page.locator(".react-flow__node").filter({ hasText: name })).toHaveCount(1);
    }
  });

  test("each row has the same two actions as the canvas, and they send the request", async ({ page, api }) => {
    const dontKnow: string[] = [];
    await api.route(`/concepts/*/dont-know`, (route) => {
      dontKnow.push(route.request().url());
      return route.fulfill({ json: { concept_id: conceptId("d"), state: "unknown" }, headers: cors(route) });
    });
    await openTopic(page, listFrames());
    await page.getByTestId("map-view-list").click();
    await expect(rows(page)).toHaveCount(4);

    await expect(page.getByRole("button", { name: "I know this: Concept d" })).toBeVisible();
    await page.getByRole("button", { name: "I don't know this: Concept d" }).click();
    await expect.poll(() => dontKnow.length).toBe(1);
    expect(dontKnow[0]).toContain(`/concepts/${conceptId("d")}/dont-know`);
    await expect(page.getByTestId("concept-panel")).toBeVisible();
  });
});

test.describe("the list view, empty state", () => {
  test("a map with only its root says there are no concepts to list", async ({ page }) => {
    await openTopic(page, rootOnlyFrames());
    await page.getByTestId("map-view-list").click();
    await expect(page.getByTestId("map-list")).toBeVisible();
    await expect(page.getByText("No concepts to list.")).toBeVisible();
    await expect(rows(page)).toHaveCount(0);
  });
});

test.describe("the list view, failures", () => {
  // The stream is read with EventSource: any refusal (not only 404) closes it, and the page says
  // the map could not be opened, with a way back.
  for (const [status, code] of [
    [500, "internal"],
    [429, "rate_limited"],
    [404, "not_found"],
  ] as const) {
    test(`a map stream answered with ${status} says the map could not be opened`, async ({ page }) => {
      await page.route(STREAM, (route) =>
        route.fulfill({
          status,
          contentType: "application/problem+json",
          headers: cors(route, status === 429 ? { "retry-after": "30" } : {}),
          json: { code, title: code, status },
        }),
      );
      await page.goto(`/topics/${TOPIC}`);
      await expect(page.getByRole("alert").filter({ hasText: "could not be opened" })).toBeVisible();
      await expect(page.getByRole("link", { name: "Back to the dashboard" })).toBeVisible();
      await expect(page.getByTestId("map-list")).toHaveCount(0);
    });
  }

  // A build that stopped leaves its concepts on the list and offers Retry; a failed retry says why.
  for (const [status, text] of [
    [500, "Something went wrong. Try again."],
    [429, "Too many attempts. Try again in 30 seconds."],
    [404, "Something went wrong. Try again."],
  ] as const) {
    test(`a retry answered with ${status} shows the failure and keeps Retry available`, async ({ page, api }) => {
      await api.route(`/topics/*/map/retry`, (route) =>
        route.fulfill({
          status,
          contentType: "application/problem+json",
          headers: cors(route, status === 429 ? { "retry-after": "30" } : {}),
          json: { code: status === 429 ? "rate_limited" : "not_found", title: "stub", status },
        }),
      );
      await openTopic(page, failedFrames());
      await expect(page.getByTestId("map-toolbar")).toContainText("The map stopped building.");

      await page.getByTestId("map-view-list").click();
      await expect(rows(page)).toHaveCount(1);

      await page.getByRole("button", { name: "Retry" }).click();
      await expect(page.getByRole("alert").filter({ hasText: text })).toBeVisible();
      await expect(page.getByRole("button", { name: "Retry" })).toBeEnabled();
      // The list still shows what was built.
      await expect(rows(page)).toHaveCount(1);
    });
  }
});

test.describe("the list view, keyboard only", () => {
  test("L opens the list, Tab walks its rows, Enter opens the tutor, Esc returns to the row, and L goes back to the canvas", async ({ page }) => {
    await openTopic(page, listFrames());
    await expect(page.getByTestId("map-toolbar")).toContainText("5 concepts");
    await page.getByTestId("map-view-map").focus();

    await page.keyboard.press("l");
    await expect(page.getByTestId("map-list")).toBeVisible();
    await expect(page.getByTestId("map-view-list")).toBeFocused();

    // Tab reaches the first concept, c: the next node to learn.
    const first = page.getByTestId("map-list").getByRole("button", { name: /^Concept c,/ });
    await tabTo(page, first);
    await page.keyboard.press("Enter");
    const tutor = page.getByTestId("tutor-panel");
    await expect(tutor).toBeVisible();
    await expect(tutor).toHaveAttribute("aria-label", /Concept c/);

    // Esc closes the tutor and focus goes back to the row that opened it.
    await page.keyboard.press("Escape");
    await expect(tutor).toHaveCount(0);
    await expect(first).toBeFocused();

    // Tab moves on to the next concept, a, and Enter opens its tutor.
    await tabTo(page, page.getByTestId("map-list").getByRole("button", { name: /^Concept a,/ }));
    await page.keyboard.press("Enter");
    await expect(tutor).toHaveAttribute("aria-label", /Concept a/);
    await page.keyboard.press("Escape");
    await expect(tutor).toHaveCount(0);

    // L goes back to the canvas, and its toggle takes focus.
    await page.keyboard.press("l");
    await expect(page.getByTestId("map-canvas")).toBeVisible();
    await expect(page.getByTestId("map-view-map")).toBeFocused();
  });
});

test.describe("the list view, axe", () => {
  // Path chips fade in over a staggered delay. Without reduced motion axe can sample a chip
  // mid-fade, and its partly transparent text reads as low contrast. Reduced motion checks the settled colors.
  test.use({ reducedMotion: "reduce" });

  for (const scheme of ["light", "dark"] as const) {
    test(`has no axe violations in ${scheme} mode`, async ({ page }) => {
      await page.addInitScript((theme) => window.localStorage.setItem("synapse-theme", theme), scheme);
      await openTopic(page, listFrames());
      await page.getByTestId("map-view-list").click();
      await expect(rows(page)).toHaveCount(4);
      if (scheme === "dark") await expect(page.locator("html")).toHaveClass(/dark/);
      else await expect(page.locator("html")).not.toHaveClass(/dark/);

      const results = await new AxeBuilder({ page }).withTags(["wcag2a", "wcag2aa"]).analyze();
      expect(results.violations).toEqual([]);
    });
  }
});

test.describe("the list view, narrow screens", () => {
  test("a phone-width screen opens the list, with no sideways scroll and every action on screen", async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 844 });
    await openTopic(page, listFrames());
    await expect(page.getByTestId("map-list")).toBeVisible();
    await expect(page.getByTestId("map-canvas")).toHaveCount(0);
    await expect(rows(page)).toHaveCount(4);

    const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
    expect(overflow).toBeLessThanOrEqual(0);

    // Both actions on every row fit inside the 390 px screen.
    const buttons = page.getByRole("button", { name: /^I (know this|don.t know this): Concept/ });
    await expect(buttons).toHaveCount(8);
    for (let index = 0; index < 8; index++) {
      const box = await buttons.nth(index).boundingBox();
      expect(box, `action ${index} is on screen`).not.toBeNull();
      expect(box!.x + box!.width).toBeLessThanOrEqual(390);
    }
  });

  test("the list is the default under 768 px, and the canvas from 768 px", async ({ page }) => {
    await page.setViewportSize({ width: 767, height: 844 });
    await openTopic(page, listFrames());
    await expect(page.getByTestId("map-list")).toBeVisible();
    await page.goto("about:blank");

    await page.setViewportSize({ width: 768, height: 844 });
    await openTopic(page, listFrames());
    await expect(page.getByTestId("map-canvas")).toBeVisible();
    await expect(page.getByTestId("map-list")).toHaveCount(0);
  });
});
