import AxeBuilder from "@axe-core/playwright";
import type { Locator, Page } from "@playwright/test";

import { cors, expect, test } from "./fixtures";
import { STREAM, TOPIC, body, conceptId, mapFrames, sse } from "./map-stubs";

// The keyboard and screen-reader route through the map: the canvas and the list. The API is
// stubbed (see fixtures.ts); the page's behaviour is under test, not the model.


const nodes = (page: Page) => page.getByTestId("concept-node");
const nodeNamed = (page: Page, ref: string): Locator => page.locator(`.react-flow__node[data-id="${ref}"]`);

/** The canvas node that has focus, by its ref, or null when focus is elsewhere. */
async function focusedNode(page: Page): Promise<string | null> {
  return page.evaluate(() => document.activeElement?.closest<HTMLElement>(".react-flow__node")?.dataset.id ?? null);
}

/** Presses Tab until a canvas node has focus. Fails if the canvas is not reached within ten presses. */
async function tabIntoCanvas(page: Page): Promise<string> {
  for (let press = 0; press < 10; press++) {
    await page.keyboard.press("Tab");
    const ref = await focusedNode(page);
    if (ref !== null) return ref;
  }
  throw new Error("Tab never reached the canvas");
}

/** Opens the map. On the canvas the three concepts are drawn (the toolbar counts the root too). */
async function openMap(page: Page, { canvas = true } = {}) {
  await page.route(STREAM, (route) => sse(route, body(mapFrames())));
  await page.goto(`/topics/${TOPIC}`);
  await expect(page.getByTestId("map-toolbar")).toContainText("4 concepts");
  if (canvas) await expect(nodes(page)).toHaveCount(3);
}

/** The zoom the canvas is drawn at, read from its viewport transform. */
async function zoomOf(page: Page): Promise<number> {
  return page.locator(".react-flow__viewport").evaluate((el) => new DOMMatrixReadOnly(getComputedStyle(el).transform).a);
}

test.describe("keyboard on the canvas", () => {
  test("Tab reaches the next node, Enter opens the tutor, Esc closes it and then leaves the canvas", async ({ page }) => {
    await openMap(page);
    await page.getByTestId("map-view-map").focus();

    // The learning path's first concept is the one Tab stops on.
    expect(await tabIntoCanvas(page)).toBe("c");

    await page.keyboard.press("Enter");
    const tutor = page.getByTestId("tutor-panel");
    await expect(tutor).toBeVisible();
    await expect(tutor).toHaveAttribute("aria-label", /Concept c/);

    // The first Esc closes the tutor; focus goes back to the node that opened it.
    await page.keyboard.press("Escape");
    await expect(tutor).toHaveCount(0);
    expect(await focusedNode(page)).toBe("c");

    // The second Esc leaves the canvas, to the toggle of the view on screen.
    await page.keyboard.press("Escape");
    await expect(page.getByTestId("map-view-map")).toBeFocused();
  });

  test("arrows move to a node, and + and - zoom the canvas", async ({ page }) => {
    await openMap(page);
    await page.getByTestId("map-view-map").focus();
    expect(await tabIntoCanvas(page)).toBe("c");

    await page.keyboard.press("ArrowRight");
    const moved = await focusedNode(page);
    expect(moved).not.toBeNull();
    expect(moved).not.toBe("c");
    // The tutor does not open on an arrow: only Enter opens it.
    await expect(page.getByTestId("tutor-panel")).toHaveCount(0);

    // Zoom starts from the stored view; + makes it larger, - makes it smaller than that again.
    const start = await zoomOf(page);
    await page.keyboard.press("+");
    await expect.poll(() => zoomOf(page)).toBeGreaterThan(start);
    const bigger = await zoomOf(page);
    await page.keyboard.press("-");
    await page.keyboard.press("-");
    await expect.poll(() => zoomOf(page)).toBeLessThan(bigger);
  });

  test("F re-centers the canvas after the learner has zoomed out", async ({ page }) => {
    await openMap(page);
    await page.getByTestId("map-view-map").focus();
    expect(await tabIntoCanvas(page)).toBe("c");

    // The fitted zoom is the one the map opens at; zooming out moves away from it.
    const fitted = await zoomOf(page);
    await page.keyboard.press("-");
    await page.keyboard.press("-");
    await expect.poll(() => zoomOf(page)).toBeLessThan(fitted);

    await page.keyboard.press("f");
    await expect.poll(() => zoomOf(page)).toBeCloseTo(fitted, 2);
  });

  test("Shift+F10 opens the action menu on the focused node, and a pick runs it", async ({ page, api }) => {
    const dontKnow: string[] = [];
    await api.route(`/concepts/*/dont-know`, (route) => {
      dontKnow.push(route.request().url());
      return route.fulfill({
        json: { concept_id: conceptId("c"), state: "unknown" },
        headers: cors(route),
      });
    });
    await openMap(page);
    await page.getByTestId("map-view-map").focus();
    expect(await tabIntoCanvas(page)).toBe("c");

    await page.keyboard.press("Shift+F10");
    const menu = page.getByRole("menu", { name: "Concept actions" });
    await expect(menu).toBeVisible();
    await expect(menu.getByRole("menuitem")).toHaveText(["Open tutor", "I know this", "I don't know this", "More depth"]);

    await page.getByRole("menuitem", { name: "I don't know this" }).focus();
    await page.keyboard.press("Enter");
    await expect(menu).toHaveCount(0);
    await expect.poll(() => dontKnow.length).toBe(1);
    expect(dontKnow[0]).toContain(`/concepts/${conceptId("c")}/dont-know`);
  });

  test("U on a focused node marks it don't know and opens its panel", async ({ page, api }) => {
    const sent: string[] = [];
    await api.route(`/concepts/*/dont-know`, (route) => {
      sent.push(route.request().url());
      return route.fulfill({ json: { concept_id: conceptId("c"), state: "unknown" }, headers: cors(route) });
    });
    await openMap(page);
    await page.getByTestId("map-view-map").focus();
    expect(await tabIntoCanvas(page)).toBe("c");

    await page.keyboard.press("u");
    await expect.poll(() => sent.length).toBe(1);
    expect(sent[0]).toContain(`/concepts/${conceptId("c")}/dont-know`);
    await expect(page.getByTestId("concept-panel")).toBeVisible();
  });

  test("K on a focused node starts the know check, not don't know", async ({ page, api }) => {
    const know: string[] = [];
    const dontKnow: string[] = [];
    await api.route(`/concepts/*/know`, (route) => {
      know.push(route.request().url());
      return route.fulfill({ status: 500, json: { detail: "stub" }, headers: cors(route) });
    });
    await api.route(`/concepts/*/dont-know`, (route) => {
      dontKnow.push(route.request().url());
      return route.fulfill({ json: { concept_id: conceptId("c"), state: "unknown" }, headers: cors(route) });
    });
    await openMap(page);
    await page.getByTestId("map-view-map").focus();
    expect(await tabIntoCanvas(page)).toBe("c");

    await page.keyboard.press("k");
    await expect.poll(() => know.length).toBe(1);
    expect(know[0]).toContain(`/concepts/${conceptId("c")}/know`);
    expect(dontKnow).toHaveLength(0);
  });

  test("a right-click opens the same menu, and a long press on touch does too", async ({ page }) => {
    await openMap(page);
    await nodeNamed(page, "a").click({ button: "right" });
    const menu = page.getByRole("menu", { name: "Concept actions" });
    await expect(menu).toBeVisible();
    await page.keyboard.press("Escape");
    await expect(menu).toHaveCount(0);

    // A long press: the touch holds for half a second, then lifts. Its click is dropped.
    await page.evaluate(() => {
      const el = document.querySelector<HTMLElement>('.react-flow__node[data-id="b"]');
      const rect = el!.getBoundingClientRect();
      const init = { pointerType: "touch", clientX: rect.left + 20, clientY: rect.top + 10, bubbles: true, pointerId: 7 };
      el!.dispatchEvent(new PointerEvent("pointerdown", init));
    });
    await expect(menu).toBeVisible({ timeout: 2000 });
    await page.evaluate(() => {
      const el = document.querySelector<HTMLElement>('.react-flow__node[data-id="b"]');
      el!.dispatchEvent(new PointerEvent("pointerup", { pointerType: "touch", bubbles: true, pointerId: 7 }));
    });
    await expect(page.getByTestId("tutor-panel")).toHaveCount(0);
  });

  test("nodes cannot be dragged: a drag on a node leaves its place on the map", async ({ page }) => {
    await openMap(page);
    const before = await nodeNamed(page, "c").boundingBox();
    const other = await nodeNamed(page, "a").boundingBox();
    expect(before && other).toBeTruthy();
    const from = { x: before!.x + before!.width / 2, y: before!.y + before!.height / 2 };
    await page.mouse.move(from.x, from.y);
    await page.mouse.down();
    await page.mouse.move(from.x + 90, from.y + 50, { steps: 10 });
    await page.mouse.up();

    // The map may pan under a drag, but the nodes keep their places relative to each other.
    const after = await nodeNamed(page, "c").boundingBox();
    const otherAfter = await nodeNamed(page, "a").boundingBox();
    expect(after && otherAfter).toBeTruthy();
    expect(after!.x - otherAfter!.x).toBeCloseTo(before!.x - other!.x, 0);
    expect(after!.y - otherAfter!.y).toBeCloseTo(before!.y - other!.y, 0);
  });
});

test.describe("the list view", () => {
  // Narrow screens open the list; wider ones keep the canvas.
  test("a phone-width screen opens the list in path order with step numbers", async ({ page, api }) => {
    await page.setViewportSize({ width: 390, height: 844 });
    await openMap(page, { canvas: false });
    await expect(page.getByTestId("map-list")).toBeVisible();
    await expect(page.getByTestId("map-canvas")).toHaveCount(0);
    await expect(page.getByTestId("map-view-list")).toHaveAttribute("aria-pressed", "true");

    const rows = page.getByTestId("list-row");
    await expect(rows).toHaveCount(3);
    await expect(rows.nth(0).getByTestId("list-step")).toContainText("Step 1");
    await expect(rows.nth(1).getByTestId("list-step")).toContainText("Step 2");
    await expect(rows.nth(2).getByTestId("list-step")).toContainText("Step 3");
    await expect(rows.nth(0)).toContainText("Concept c");

    // An action from the list, by keyboard: "I don't know this" on the second concept.
    const sent: string[] = [];
    await api.route(`/concepts/*/dont-know`, (route) => {
      sent.push(route.request().url());
      return route.fulfill({ json: { concept_id: conceptId("a"), state: "unknown" }, headers: cors(route) });
    });
    await page.getByRole("button", { name: "I don't know this: Concept a" }).focus();
    await page.keyboard.press("Enter");
    await expect.poll(() => sent.length).toBe(1);
    expect(sent[0]).toContain(`/concepts/${conceptId("a")}/dont-know`);
  });

  test("L switches the canvas for the list, and the list has no axe violations", async ({ page }) => {
    await openMap(page);
    await page.getByTestId("map-view-map").focus();
    await page.keyboard.press("l");
    await expect(page.getByTestId("map-list")).toBeVisible();
    await expect(page.getByTestId("map-view-list")).toBeFocused();

    // Every row names its concept and its state, and its two actions are labelled.
    await expect(page.getByTestId("list-row")).toHaveCount(3);
    await expect(page.getByRole("button", { name: /^Concept c, Unknown/ })).toBeVisible();

    const results = await new AxeBuilder({ page })
      .exclude(".react-flow")
      .withTags(["wcag2a", "wcag2aa"])
      .analyze();
    expect(results.violations).toEqual([]);

    await page.keyboard.press("L");
    await expect(page.getByTestId("map-canvas")).toBeVisible();
  });
});
