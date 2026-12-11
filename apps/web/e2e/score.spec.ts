import AxeBuilder from "@axe-core/playwright";
import type { Locator, Page, Route } from "@playwright/test";

import { type Api, cors, expect, test } from "./fixtures";

// "Why this score?" from the map and from Memory, with the API stubbed. The API computes the score
// and each effect; the page only shows them.

const TOPIC = "11111111-1111-4111-8111-111111111111";
const ROOT = "55555555-5555-4555-8555-555555555555";
const LOOPS = "33333333-3333-4333-8333-333333333333";
const MESSAGE = "88888888-8888-4888-8888-888888888888";

const frames = [
  { type: "map.node", ref: "root", name: "Python", description: "About it", depth: 0 },
  { type: "map.node", ref: "loops", name: "Loops", description: "About loops", depth: 1 },
  {
    type: "map.states",
    nodes: [
      { ref: "root", concept_id: ROOT, state: "unknown", visible: true, revealable: false },
      { ref: "loops", concept_id: LOOPS, state: "learning", visible: true, revealable: false, misconception: true, score: 0.68 },
    ],
    known_hidden: 0,
  },
  { type: "map.path", order: ["loops"] },
  { type: "map.done", base_map_id: "22222222-2222-4222-8222-222222222222", nodes: 2, edges: 0, dropped_edges: [] },
];

function sse(route: Route) {
  const lines = ["retry: 100", ""];
  frames.forEach((event, index) => {
    lines.push(`id: ${index + 1}-0`, `event: ${event.type}`, `data: ${JSON.stringify({ v: 1, ...event })}`, "");
  });
  return route.fulfill({
    status: 200,
    contentType: "text/event-stream",
    headers: cors(route, { "cache-control": "no-cache" }),
    body: `${lines.join("\n")}\n`,
  });
}

const SCORE = {
  concept_id: LOOPS,
  state: "learning",
  score: 0.68,
  config_version: "1+fsrs-6.3",
  misconception: true,
  events: [
    { occurred_at: "2026-12-09T12:00:00Z", signal: "check_answer", passed: false, effect: -0.08, raised: false, source: { kind: "check", question: "What does a for loop do?", answered_correctly: false } },
    { occurred_at: "2026-12-08T12:00:00Z", signal: "chat_signal", passed: true, effect: 0.12, raised: true, source: { kind: "message", topic_id: TOPIC, message_id: MESSAGE } },
    { occurred_at: "2026-12-07T12:00:00Z", signal: "probe_answer", passed: true, effect: 0.64, raised: true, source: null },
  ],
};

const MEMORY_ITEM = {
  concept_id: LOOPS,
  name: "Loops",
  topics: [{ topic_id: TOPIC, name: "Python" }],
  state: "learning",
  misconception: true,
  score: 0.68,
  last_activity: "2026-12-09T12:00:00Z",
  notes: 0,
};

const stubMemory = async (api: Api) => {
  await api.json("/memory*", { items: [MEMORY_ITEM], next_cursor: null });
  await api.json(`/memory/concepts/${LOOPS}/notes`, { items: [] });
};

/** The page's own alerts inside `scope`; Next.js adds an empty route announcer with that role. */
const alertIn = (scope: Locator) => scope.getByRole("alert").filter({ hasText: /\S/ });

async function openMap(page: Page) {
  await page.goto(`/topics/${TOPIC}`);
  await expect(page.getByTestId("map-live")).toHaveText("Map ready.");
  // The desktop project opens the canvas already; the click keeps these tests on it.
  await page.getByTestId("map-view-map").click();
}

const memoryChip = (page: Page) =>
  page.getByTestId("memory-row").getByRole("button", { name: /Learning 0\.68/ });

async function expectNoAxeViolations(page: Page) {
  expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);
}

async function tabTo(page: Page, target: Locator) {
  for (let press = 0; press < 30; press += 1) {
    await page.keyboard.press("Tab");
    if (await target.evaluate((el) => el === document.activeElement)) break;
  }
  await expect(target).toBeFocused();
}

test.beforeEach(async ({ page, api }) => {
  await page.route(`**/v1/topics/${TOPIC}/map/stream`, sse);
  await api.json(`/concepts/${LOOPS}/score`, SCORE);
});

test("the chip opens the explainer in the tutor panel, and its message link goes to the thread", async ({ page }) => {
  await page.goto(`/topics/${TOPIC}`);
  await expect(page.getByTestId("map-live")).toHaveText("Map ready.");
  await page.locator(".react-flow__node-concept").filter({ hasText: "Loops" }).focus();
  await page.keyboard.press("Enter");

  const chip = page.getByTestId("tutor-state-chip").getByRole("button");
  await expect(chip).toContainText("Learning 0.68");
  await chip.focus();
  await page.keyboard.press("Enter");

  const explainer = page.getByTestId("tutor-panel").getByTestId("score-explainer");
  await expect(explainer.getByTestId("score-value")).toContainText("0.68");
  await expect(explainer.getByTestId("score-effect")).toHaveText(["−0.08", "+0.12", "+0.64"]);
  await expect(explainer.getByTestId("score-config")).toHaveText("Config version 1+fsrs-6.3");
  await expect(explainer.getByTestId("score-flag")).toContainText(
    "Answer a question on this point correctly to clear it.",
  );
  await explainer.getByRole("button", { name: "Check" }).click();
  await expect(explainer.getByTestId("score-check")).toContainText("What does a for loop do?");

  await explainer.getByRole("link", { name: "Message" }).click();
  await expect(page.getByTestId("score-explainer")).toHaveCount(0);
  await expect(page.locator(`[data-message-id="${MESSAGE}"]`)).toBeFocused();
});

test("the score on a node opens the explainer, and Escape goes back to the thread", async ({ page }) => {
  await page.goto(`/topics/${TOPIC}`);
  await expect(page.getByTestId("map-live")).toHaveText("Map ready.");
  const score = page.getByTestId("node-score");
  await score.focus();
  await page.keyboard.press("Enter");
  await expect(page.getByTestId("score-explainer")).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(page.getByTestId("score-explainer")).toHaveCount(0);
  await expect(page.getByTestId("tutor-panel")).toBeVisible();
});

test("a link to a source message opens the concept's thread at that message", async ({ page }) => {
  await page.goto(`/topics/${TOPIC}?concept=${LOOPS}&message=${MESSAGE}`);
  await expect(page.locator(`[data-message-id="${MESSAGE}"]`)).toBeFocused();
});

test("on a small screen a memory row's score opens as a full-screen sheet", async ({ page, api }) => {
  await page.setViewportSize({ width: 390, height: 800 });
  await stubMemory(api);
  await page.goto("/memory");
  const chip = page.getByRole("button", { name: /Learning 0\.68/ });
  await chip.click();
  const sheet = page.getByTestId("score-sheet");
  await expect(sheet.getByTestId("score-value")).toContainText("0.68");
  expect((await sheet.boundingBox())?.width).toBe(390);
  // The list behind the sheet cannot be reached with the keyboard.
  for (let press = 0; press < 8; press += 1) {
    await page.keyboard.press("Tab");
    await expect(sheet.locator(":focus")).toHaveCount(1);
  }
  await page.keyboard.press("Escape");
  await expect(sheet).toHaveCount(0);
  await expect(chip).toBeFocused();
});

test("each row of the table has its date, signal, signed effect and source", async ({ page }) => {
  await openMap(page);
  await page.getByTestId("node-score").click();
  const explainer = page.getByTestId("score-explainer");

  // Newest first, as the API sends them.
  const rows = explainer.getByTestId("score-event");
  await expect(rows).toHaveCount(3);
  await expect(rows.locator("time")).toHaveText(["Dec 9, 2026", "Dec 8, 2026", "Dec 7, 2026"]);
  await expect(rows.nth(0)).toContainText("Check question");
  await expect(rows.nth(1)).toContainText("Chat signal (weak)");
  await expect(rows.nth(2)).toContainText("Probe question");
  await expect(rows.nth(0).getByRole("button", { name: "Check" })).toBeVisible();
  await expect(rows.nth(1).getByRole("link", { name: "Message" })).toBeVisible();
  await expect(rows.nth(2)).toContainText("No source");
  await expect(explainer.getByTestId("score-value")).toHaveCSS("font-size", "24px");

  // A gain and a loss differ in colour as well as in sign.
  const colour = (index: number) =>
    explainer.getByTestId("score-effect").nth(index).evaluate((el) => getComputedStyle(el).color);
  expect(await colour(0)).not.toBe(await colour(1));
  expect(await colour(1)).toBe(await colour(2));
});

test("the chip on the concept panel opens the explainer, and Close goes back", async ({ page }) => {
  await openMap(page);
  await page.locator(".react-flow__node-concept").filter({ hasText: "Loops" }).focus();
  await page.keyboard.press("Enter");
  await page.getByTestId("panel-state-chip").getByRole("button").click();
  const explainer = page.getByTestId("tutor-panel").getByTestId("score-explainer");
  await expect(explainer.getByTestId("score-value")).toContainText("0.68");
  await explainer.getByRole("button", { name: "Close the score explainer" }).click();
  await expect(page.getByTestId("score-explainer")).toHaveCount(0);
  await expect(page.getByTestId("tutor-panel")).toBeFocused();
});

test("on a wide screen a memory row's score opens in a panel at the side", async ({ page, api }) => {
  await stubMemory(api);
  await page.goto("/memory");
  await memoryChip(page).click();
  const sheet = page.getByTestId("score-sheet");
  await expect(sheet.getByTestId("score-value")).toContainText("0.68");
  await expect(sheet.getByTestId("score-config")).toHaveText("Config version 1+fsrs-6.3");
  const box = (await sheet.boundingBox())!;
  const width = page.viewportSize()!.width;
  expect(box.width).toBeLessThan(width / 2);
  expect(box.x + box.width).toBe(width);
  await sheet.getByRole("button", { name: "Close the score explainer" }).click();
  await expect(sheet).toHaveCount(0);
  await expect(memoryChip(page)).toBeFocused();
});

test("a message link in the Memory sheet opens the topic at that message", async ({ page, api }) => {
  await stubMemory(api);
  await page.goto("/memory");
  await memoryChip(page).click();
  await page.getByTestId("score-sheet").getByRole("link", { name: "Message" }).click();
  await expect(page).toHaveURL(new RegExp(`/topics/${TOPIC}\\?concept=${LOOPS}&message=${MESSAGE}`));
  await expect(page.locator(`[data-message-id="${MESSAGE}"]`)).toBeFocused();
});

test("the keyboard alone opens a memory row's score, reads a check and closes", async ({
  page,
  api,
}) => {
  await stubMemory(api);
  await page.goto("/memory");
  const chip = memoryChip(page);
  await expect(chip).toBeVisible();
  await tabTo(page, chip);
  await page.keyboard.press("Enter");
  const sheet = page.getByTestId("score-sheet");
  await expect(sheet.getByTestId("score-value")).toContainText("0.68");

  const check = sheet.getByRole("button", { name: "Check" });
  await tabTo(page, check);
  await page.keyboard.press("Enter");
  await expect(check).toHaveAttribute("aria-expanded", "true");
  await expect(sheet.getByTestId("score-check")).toContainText("You answered incorrectly.");
  await page.keyboard.press("Enter");
  await expect(sheet.getByTestId("score-check")).toHaveCount(0);

  await page.keyboard.press("Escape");
  await expect(sheet).toHaveCount(0);
  await expect(chip).toBeFocused();
});

test("a score with no events says so and still shows the config version", async ({ page, api }) => {
  await api.json(`/concepts/${LOOPS}/score`, { ...SCORE, score: 0, misconception: false, events: [] });
  await openMap(page);
  await page.getByTestId("node-score").click();
  const explainer = page.getByTestId("score-explainer");
  await expect(explainer.getByText("Nothing has changed this score yet.")).toBeVisible();
  await expect(explainer.getByTestId("score-value")).toContainText("0.00");
  await expect(explainer.getByRole("table")).toHaveCount(0);
  await expect(explainer.getByTestId("score-flag")).toHaveCount(0);
  await expect(explainer.getByTestId("score-config")).toBeVisible();
});

const FAILURES: { status: number; code: string; headers: Record<string, string>; text: string }[] = [
  { status: 500, code: "internal_error", headers: {}, text: "Something went wrong. Try again." },
  {
    status: 429,
    code: "rate_limited",
    headers: { "Retry-After": "30" },
    text: "Too many attempts. Try again in 30 seconds.",
  },
  { status: 404, code: "not_found", headers: {}, text: "Something went wrong. Try again." },
];

for (const failure of FAILURES) {
  /** The first request fails, later ones answer. */
  const failOnce = async (api: Api) => {
    let asked = 0;
    await api.route(`/concepts/${LOOPS}/score`, (route: Route) => {
      asked += 1;
      if (asked > 1) return route.fallback();
      return route.fulfill({
        status: failure.status,
        contentType: "application/problem+json",
        headers: cors(route, failure.headers),
        body: JSON.stringify({ code: failure.code, title: "Failed", status: failure.status }),
      });
    });
  };

  test(`a ${failure.status} in the tutor panel is said plainly, and opening again retries`, async ({
    page,
    api,
  }) => {
    await failOnce(api);
    await openMap(page);
    await page.getByTestId("node-score").click();
    const explainer = page.getByTestId("score-explainer");
    await expect(alertIn(explainer)).toHaveText(failure.text);
    await expect(explainer.getByTestId("score-value")).toHaveCount(0);
    await expect(explainer.getByText("Loading the evidence…")).toHaveCount(0);

    await explainer.getByRole("button", { name: "Close the score explainer" }).click();
    await page.getByTestId("tutor-state-chip").getByRole("button").click();
    await expect(page.getByTestId("score-value")).toContainText("0.68");
  });

  test(`a ${failure.status} in the Memory sheet leaves the list usable`, async ({ page, api }) => {
    await stubMemory(api);
    await failOnce(api);
    await page.goto("/memory");
    await memoryChip(page).click();
    const sheet = page.getByTestId("score-sheet");
    await expect(alertIn(sheet)).toHaveText(failure.text);
    await expect(sheet.getByTestId("score-value")).toHaveCount(0);
    await page.keyboard.press("Escape");
    await expect(sheet).toHaveCount(0);
    await memoryChip(page).click();
    await expect(sheet.getByTestId("score-value")).toContainText("0.68");
  });
}

for (const scheme of ["light", "dark"] as const) {
  const useScheme = (page: Page) =>
    page.addInitScript((value) => window.localStorage.setItem("synapse-theme", value), scheme);
  const expectScheme = async (page: Page) => {
    if (scheme === "dark") await expect(page.locator("html")).toHaveClass(/dark/);
    else await expect(page.locator("html")).not.toHaveClass(/dark/);
  };

  test(`the explainer in the tutor panel has no axe violations in ${scheme} mode`, async ({
    page,
  }) => {
    await useScheme(page);
    await openMap(page);
    await expectScheme(page);
    await page.getByTestId("node-score").click();
    const explainer = page.getByTestId("score-explainer");
    await explainer.getByRole("button", { name: "Check" }).click();
    await expect(explainer.getByTestId("score-check")).toBeVisible();
    await expectNoAxeViolations(page);
  });

  test(`the Memory sheet, its empty and failed states have no axe violations in ${scheme} mode`, async ({
    page,
    api,
  }) => {
    await useScheme(page);
    await stubMemory(api);
    await page.goto("/memory");
    await expectScheme(page);
    const sheet = page.getByTestId("score-sheet");
    await memoryChip(page).click();
    await expect(sheet.getByTestId("score-value")).toBeVisible();
    await expectNoAxeViolations(page);
    await page.keyboard.press("Escape");

    await api.json(`/concepts/${LOOPS}/score`, { ...SCORE, misconception: false, events: [] });
    await memoryChip(page).click();
    await expect(sheet.getByText("Nothing has changed this score yet.")).toBeVisible();
    await expectNoAxeViolations(page);
    await page.keyboard.press("Escape");

    await api.json(`/concepts/${LOOPS}/score`, { code: "internal_error" }, 500);
    await memoryChip(page).click();
    await expect(alertIn(sheet)).toBeVisible();
    await expectNoAxeViolations(page);
  });
}

test("on a narrow screen the map's explainer fills the screen and fits its width", async ({
  page,
}) => {
  await page.setViewportSize({ width: 360, height: 740 });
  await openMap(page);
  const score = page.getByTestId("node-score");
  await score.focus();
  await page.keyboard.press("Enter");
  const panel = page.getByTestId("tutor-panel");
  const explainer = panel.getByTestId("score-explainer");
  await expect(explainer.getByTestId("score-value")).toContainText("0.68");
  expect(await panel.boundingBox()).toEqual({ x: 0, y: 0, width: 360, height: 740 });

  // The whole table, the opened check included, stays inside the screen.
  await explainer.getByRole("button", { name: "Check" }).click();
  const table = (await explainer.getByRole("table").boundingBox())!;
  expect(table.x).toBeGreaterThanOrEqual(0);
  expect(table.x + table.width).toBeLessThanOrEqual(360);
  await expect(explainer.getByTestId("score-config")).toBeInViewport();

  await panel.getByRole("button", { name: "Back to the map" }).click();
  await expect(panel).toHaveCount(0);
});
