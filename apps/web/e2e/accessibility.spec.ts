import type { Page, Route } from "@playwright/test";

import { DESKTOP, PHONE, axeViolations, sidewaysScroll, smallTargets } from "./a11y";
import { type Api, expect, test } from "./fixtures";

// Every non-map surface, checked for WCAG 2.1 AA with axe, for 44px touch targets on a phone, for
// reflow at 200% zoom (no sideways scroll), and for the four layout breakpoints. The API is stubbed
// (fixtures.ts), so the pages are tested without a model, an account or a database.

const TOPIC = "11111111-1111-4111-8111-111111111111";
const STREAM = `**/v1/topics/${TOPIC}/map/stream`;
const ROOT = "55555555-5555-4555-8555-555555555555";
const LOOPS = "33333333-3333-4333-8333-333333333333";
const VERIFICATION = "44444444-4444-4444-8444-444444444444";

const SURFACES = [
  { name: "dashboard", path: "/" },
  { name: "topics", path: "/topics" },
  { name: "review", path: "/review" },
  { name: "memory", path: "/memory" },
  { name: "settings", path: "/settings" },
  { name: "LLM key settings", path: "/settings/llm-key" },
  { name: "reminder settings", path: "/settings/reminders" },
  { name: "sessions settings", path: "/settings/sessions" },
  { name: "access log", path: "/settings/access-log" },
  { name: "delete account", path: "/settings/delete-account" },
] as const;

const frame = (id: string, event: object) => ({ id, event });
const FRAMES = [
  frame("1-0", {
    type: "map.node",
    ref: "root",
    name: "Python",
    description: "About it",
    depth: 0,
  }),
  frame("2-0", {
    type: "map.node",
    ref: "loops",
    name: "Loops",
    description: "About loops",
    depth: 1,
  }),
  frame("3-0", {
    type: "map.edge",
    src: "loops",
    dst: "root",
    edge_type: "prerequisite_of",
  }),
  frame("4-0", {
    type: "map.states",
    nodes: [
      {
        ref: "root",
        concept_id: ROOT,
        state: "unknown",
        visible: true,
        revealable: false,
      },
      {
        ref: "loops",
        concept_id: LOOPS,
        state: "unknown",
        visible: true,
        revealable: false,
      },
    ],
    known_hidden: 0,
  }),
  frame("5-0", { type: "map.path", order: ["loops"] }),
  frame("6-0", {
    type: "map.done",
    base_map_id: "22222222-2222-4222-8222-222222222222",
    nodes: 2,
    edges: 1,
    dropped_edges: [],
  }),
];

function sse(route: Route) {
  const origin = route.request().headers().origin ?? "*";
  const lines = ["retry: 100", ""];
  for (const { id, event } of FRAMES) {
    const { type } = event as { type: string };
    lines.push(
      `id: ${id}`,
      `event: ${type}`,
      `data: ${JSON.stringify({ v: 1, ...event })}`,
      "",
    );
  }
  return route.fulfill({
    status: 200,
    contentType: "text/event-stream",
    headers: {
      "access-control-allow-origin": origin,
      "access-control-allow-credentials": "true",
      "cache-control": "no-cache",
    },
    body: `${lines.join("\n")}\n`,
  });
}

/** Stubs the lists a surface reads on load but the shared fixture does not answer, then opens it. */
async function openSurface(page: Page, api: Api, path: string) {
  await api.json("/reviews", {
    due_total: 0,
    cap: 20,
    items: [],
    left_out: 0,
    next_due_at: null,
    grading_available: true,
    grading_resets_on: null,
  });
  await api.json("/audit/events", { items: [], next_cursor: null });
  await page.goto(path);
  await expect(page.locator("main h1").first()).toBeVisible();
}

/** Opens the map's tutor panel the way a learner does: from the learning path chip. */
async function openTutor(page: Page) {
  await page.route(STREAM, sse);
  await page.goto(`/topics/${TOPIC}`);
  await expect(page.getByTestId("map-live")).toHaveText("Map ready.");
  await page.getByTestId("path-chip").click();
  await expect(page.getByTestId("tutor-panel")).toBeVisible();
}

for (const scheme of ["light", "dark"] as const) {
  for (const surface of SURFACES) {
    test(`${surface.name} has no WCAG 2.1 AA violations in ${scheme} mode`, async ({
      page,
      api,
    }) => {
      await page.setViewportSize(DESKTOP);
      await page.addInitScript(
        (value) => window.localStorage.setItem("synapse-theme", value),
        scheme,
      );
      await openSurface(page, api, surface.path);
      expect(await axeViolations(page)).toEqual([]);
    });
  }
}

test("the tutor panel and the concept card have no WCAG 2.1 AA violations", async ({
  page,
}) => {
  await page.setViewportSize(DESKTOP);
  await openTutor(page);
  expect(await axeViolations(page, '[data-testid="tutor-panel"]')).toEqual([]);

  await page.getByRole("button", { name: "Close the tutor" }).click();
  await page.locator(".react-flow__node-concept").first().focus();
  await page.keyboard.press("Enter");
  await expect(page.getByTestId("concept-panel")).toBeVisible();
  expect(await axeViolations(page, '[data-testid="concept-panel"]')).toEqual(
    [],
  );
});

test("the check card has no WCAG 2.1 AA violations", async ({ page }) => {
  await page.setViewportSize(DESKTOP);
  await page.route(`**/v1/concepts/${LOOPS}/know`, (route) =>
    route.fulfill({
      json: {
        id: VERIFICATION,
        concept_id: LOOPS,
        status: "verifying",
        chip: "Verifying",
        questions: [
          {
            id: "q1",
            level: "recall",
            kind: "mcq",
            stem: "What does a for loop do?",
            options: ["Repeats a block", "Defines a class", "Imports a module"],
            answered: false,
          },
        ],
      },
    }),
  );
  await page.route(STREAM, sse);
  await page.goto(`/topics/${TOPIC}`);
  await expect(page.getByTestId("map-live")).toHaveText("Map ready.");
  await page.locator(".react-flow__node-concept").first().focus();
  await page.keyboard.press("Enter");
  await expect(page.getByTestId("concept-panel")).toBeVisible();
  await page.keyboard.press("k");
  await expect(page.getByTestId("check-card")).toBeVisible();
  expect(await axeViolations(page, '[data-testid="check-card"]')).toEqual([]);
});

// Between 768 and 1023 px the map is dimmed behind the tutor, by design. axe reads the dimmed text
// as a contrast failure, but that text is inactive background while the panel is open, so this checks
// the panel itself. The map's contrast is checked at the desktop and phone widths above.
test("the tutor overlaying the dimmed map at 900 px has no WCAG 2.1 AA violations", async ({
  page,
}) => {
  await page.setViewportSize({ width: 900, height: 900 });
  await openTutor(page);
  expect(await axeViolations(page, '[data-testid="tutor-panel"]')).toEqual([]);
});

for (const surface of SURFACES) {
  test(`${surface.name} has no WCAG 2.1 AA violations on a phone`, async ({
    page,
    api,
  }) => {
    await page.setViewportSize(PHONE);
    await openSurface(page, api, surface.path);
    expect(await axeViolations(page)).toEqual([]);
  });

  test(`${surface.name} has 44px touch targets on a phone`, async ({
    page,
    api,
  }) => {
    await page.setViewportSize(PHONE);
    await openSurface(page, api, surface.path);
    expect(await smallTargets(page)).toEqual([]);
  });
}

test("the tutor is a full-screen sheet with 44px targets on a phone, and the map opens as a list", async ({
  page,
}) => {
  await page.setViewportSize(PHONE);
  await openTutor(page);
  const panel = await page.getByTestId("tutor-panel").boundingBox();
  expect(panel?.width).toBe(PHONE.width);
  expect(panel?.height).toBe(PHONE.height);
  await expect(page.getByTestId("map-list")).toBeAttached();
  await expect(page.getByTestId("map-canvas")).toHaveCount(0);
  expect(await smallTargets(page)).toEqual([]);
  expect(await axeViolations(page, '[data-testid="tutor-panel"]')).toEqual([]);
});

test("the app rail becomes a bottom bar below 768 px and stays a rail from 768 px", async ({
  page,
  api,
}) => {
  await openSurface(page, api, "/");
  await page.setViewportSize(PHONE);
  await expect(
    page.getByRole("navigation", { name: "Main (mobile)" }),
  ).toBeVisible();
  await expect(
    page.getByRole("navigation", { name: "Main", exact: true }),
  ).toBeHidden();

  await page.setViewportSize({ width: 768, height: 900 });
  await expect(
    page.getByRole("navigation", { name: "Main", exact: true }),
  ).toBeVisible();
  await expect(
    page.getByRole("navigation", { name: "Main (mobile)" }),
  ).toBeHidden();
});

test("at 1440 px the tutor panel is 520 px wide beside the map", async ({
  page,
}) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await openTutor(page);
  const panel = await page.getByTestId("tutor-panel").boundingBox();
  const map = await page.getByTestId("map-canvas").boundingBox();
  expect(panel?.width).toBe(520);
  expect(map && panel && map.x + map.width <= panel.x + 1).toBe(true);
});

test("at 1200 px the tutor panel is the standard 440 px beside the map", async ({
  page,
}) => {
  await page.setViewportSize({ width: 1200, height: 900 });
  await openTutor(page);
  const panel = await page.getByTestId("tutor-panel").boundingBox();
  const map = await page.getByTestId("map-canvas").boundingBox();
  expect(panel?.width).toBe(440);
  expect(map && panel && map.x + map.width <= panel.x + 1).toBe(true);
});

test("at 900 px the tutor panel overlays the right 60% of the map, which stays visible", async ({
  page,
}) => {
  await page.setViewportSize({ width: 900, height: 900 });
  await openTutor(page);
  const panel = await page.getByTestId("tutor-panel").boundingBox();
  const map = await page.getByTestId("map-canvas").boundingBox();
  expect(map).not.toBeNull();
  expect(panel).not.toBeNull();
  if (!panel || !map) return;
  expect(Math.abs(panel.width - map.width * 0.6)).toBeLessThanOrEqual(2);
  expect(
    Math.abs(panel.x - (map.x + map.width * 0.4)),
    JSON.stringify({ panel, map }),
  ).toBeLessThanOrEqual(2);
  await expect(page.getByTestId("map-canvas")).toBeVisible();
  const mapOpacity = () =>
    page.getByTestId("map-canvas").evaluate((el: Element) => {
      let opacity = 1;
      for (let node: Element | null = el; node; node = node.parentElement) {
        opacity *= Number(getComputedStyle(node).opacity);
      }
      return opacity;
    });
  // The dimming fades in, so wait for it to settle before judging how dim the map is.
  await expect.poll(mapOpacity).toBeLessThan(0.6);
  expect(await mapOpacity()).toBeGreaterThan(0.2);
});

test("below 768 px the map opens as a list and the tutor is full screen", async ({
  page,
}) => {
  await page.setViewportSize(PHONE);
  await openTutor(page);
  await expect(page.getByTestId("tutor-panel")).toBeVisible();
  await page.getByRole("button", { name: "Back to the map" }).click();
  await expect(page.getByTestId("tutor-panel")).toHaveCount(0);
  await expect(page.getByTestId("map-list")).toBeVisible();
});

for (const width of [640, 320]) {
  // 640 CSS px is the width a 1280 px window has at 200% zoom; 320 px is the WCAG 1.4.10 reflow width.
  for (const surface of SURFACES) {
    test(`${surface.name} reflows without sideways scroll at ${width} px`, async ({
      page,
      api,
    }) => {
      await page.setViewportSize({ width, height: 800 });
      await openSurface(page, api, surface.path);
      expect(await sidewaysScroll(page)).toBe(0);
    });
  }

  test(`the tutor and the map list reflow without sideways scroll at ${width} px`, async ({
    page,
  }) => {
    await page.setViewportSize({ width, height: 800 });
    await openTutor(page);
    expect(await sidewaysScroll(page)).toBe(0);
    await page.getByRole("button", { name: "Back to the map" }).click();
    await expect(page.getByTestId("map-list")).toBeVisible();
    expect(await sidewaysScroll(page)).toBe(0);
  });
}
