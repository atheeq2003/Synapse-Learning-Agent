import AxeBuilder from "@axe-core/playwright";
import { type Page } from "@playwright/test";

import { type Api, cors, expect, test } from "./fixtures";

// The command palette (Ctrl+K / ⌘K) and the global keys, with the API stubbed. The palette only
// lists what the API sent: this spec checks that it jumps, starts actions and stays out of the way
// while the learner types.

const CALCULUS = "11111111-1111-4111-8111-111111111111";
const DERIVATIVES = "aaaaaaa1-0000-4000-8000-000000000001";

const TOPICS = [
  {
    topic_id: CALCULUS,
    concept_id: "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb",
    name: "Calculus",
    created_at: "2026-12-04T10:00:00Z",
    map_ready: true,
    counts: { learned: 0, fading: 0, learning: 0, unknown: 6, total: 6 },
  },
];

const DASHBOARD = {
  due_reviews: 0,
  next_review_at: null,
  next_steps: [],
  pending_grades: [],
  guided: [],
  topics: [],
  graph: [
    {
      topic_id: CALCULUS,
      name: "Calculus",
      concepts: [{ concept_id: DERIVATIVES, name: "Derivatives", state: "learning", score: 0.4 }],
    },
  ],
};

const EMPTY_REVIEWS = {
  due_total: 0,
  items: [],
  left_out: 0,
  cap: 20,
  grading_available: true,
  grading_resets_on: null,
  next_due_at: null,
};

/** The palette's search box. */
const search = (page: Page) =>
  page.getByRole("combobox", { name: "Search topics, concepts and actions" });

/** The palette's dialog. */
const palette = (page: Page) => page.getByRole("dialog", { name: "Command palette" });

/** The shortcut list dialog opened by `?`. */
const help = (page: Page) => page.getByRole("dialog", { name: "Keyboard shortcuts" });

const PALETTE_MESSAGE = "Topics and concepts can't be loaded right now. Actions still work.";

/** Opens `/topics` and waits for its list, which the page fetches: the keys are live once it shows. */
async function visitTopics(page: Page) {
  await page.goto("/topics");
  await expect(page.getByRole("heading", { name: "Topics" })).toBeVisible();
}

/**
 * Opens `/memory` and waits for its search box. This page does not load topics or the dashboard,
 * so a failure stubbed for those two calls reaches only the palette.
 */
async function visitMemory(page: Page) {
  await page.goto("/memory");
  await expect(page.getByRole("searchbox", { name: "Search concepts" })).toBeVisible();
}

async function openPalette(page: Page) {
  await page.keyboard.press("Control+k");
  await expect(palette(page)).toBeVisible();
  await expect(search(page)).toBeFocused();
}

/** Makes every GET on a `/v1` path fail with the given status, as a problem response. */
async function fail(api: Api, path: string, status: 404 | 429 | 500) {
  const code = { 404: "not_found", 429: "rate_limited", 500: "internal" }[status];
  await api.route(path, (route) => {
    if (route.request().method() !== "GET") return route.fallback();
    return route.fulfill({
      status,
      contentType: "application/problem+json",
      headers: cors(route, status === 429 ? { "retry-after": "30" } : {}),
      body: JSON.stringify({ code, title: `Status ${status}`, status }),
    });
  });
}

async function expectNoAxeViolations(page: Page) {
  const results = await new AxeBuilder({ page }).withTags(["wcag2a", "wcag2aa"]).analyze();
  expect(results.violations).toEqual([]);
}

test("Ctrl+K opens the palette, and Escape closes it", async ({ page, api }) => {
  await api.json("/topics", { items: TOPICS });
  await visitTopics(page);
  await openPalette(page);
  await page.keyboard.press("Escape");
  await expect(palette(page)).toBeHidden();
});

test("a topic is found by typing and Enter opens its map", async ({ page, api }) => {
  await api.json("/topics", { items: TOPICS });
  await visitTopics(page);
  await openPalette(page);
  await search(page).fill("calc");
  await expect(page.getByRole("option").first()).toHaveText(/Calculus/);
  await page.keyboard.press("Enter");
  await expect(page).toHaveURL(new RegExp(`/topics/${CALCULUS}$`));
});

test("a concept is found and opens in its topic's tutor", async ({ page, api }) => {
  await api.json("/topics", { items: TOPICS });
  await api.json("/dashboard", DASHBOARD);
  await visitTopics(page);
  await openPalette(page);
  await search(page).fill("deriv");
  await page.getByRole("option", { name: /Derivatives/ }).click();
  await expect(page).toHaveURL(new RegExp(`/topics/${CALCULUS}\\?concept=${DERIVATIVES}$`));
});

test("arrow keys move the highlighted entry, and Enter runs it", async ({ page, api }) => {
  await api.json("/topics", { items: TOPICS });
  await visitTopics(page);
  await openPalette(page);
  // The first entry is New topic; one arrow down is Start reviews.
  await expect(page.getByRole("option").first()).toHaveAttribute("aria-selected", "true");
  await page.keyboard.press("ArrowDown");
  await expect(page.getByRole("option", { name: /Start reviews/ })).toHaveAttribute(
    "aria-selected",
    "true",
  );
  await api.json("/reviews", EMPTY_REVIEWS);
  await page.keyboard.press("Enter");
  await expect(page).toHaveURL(/\/review$/);
});

test("ArrowUp from the first entry wraps to the last", async ({ page, api }) => {
  await api.json("/topics", { items: [] });
  await visitMemory(page);
  await openPalette(page);
  // With nothing saved, the last action is Memory.
  await page.keyboard.press("ArrowUp");
  await expect(page.getByRole("option", { name: /Memory/ })).toHaveAttribute("aria-selected", "true");
});

test("the palette starts a new topic", async ({ page, api }) => {
  await api.json("/topics", { items: TOPICS });
  await visitTopics(page);
  await openPalette(page);
  await search(page).fill("new topic");
  await page.keyboard.press("Enter");
  await expect(page.getByRole("dialog", { name: "New topic" })).toBeVisible();
});

test("the palette lists the shortcuts", async ({ page, api }) => {
  await api.json("/topics", { items: TOPICS });
  await visitTopics(page);
  await openPalette(page);
  await search(page).fill("shortcuts");
  await page.keyboard.press("Enter");
  await expect(help(page)).toBeVisible();
});

test("with nothing saved yet the palette lists only the actions", async ({ page, api }) => {
  await api.json("/topics", { items: [] });
  await api.json("/dashboard", { ...DASHBOARD, graph: [] });
  await visitMemory(page);
  await openPalette(page);
  await expect(page.getByRole("option")).toHaveCount(5);
  await expect(page.getByRole("option", { name: /Calculus|Derivatives/ })).toHaveCount(0);
  await expect(page.getByText(PALETTE_MESSAGE)).toHaveCount(0);
});

test("a query that matches nothing says so, and Enter runs nothing", async ({ page, api }) => {
  await api.json("/topics", { items: TOPICS });
  await visitTopics(page);
  await openPalette(page);
  await search(page).fill("zzzz");
  await expect(page.getByRole("status").filter({ hasText: "No matches." })).toBeVisible();
  await expect(page.getByRole("option")).toHaveCount(0);
  await page.keyboard.press("Enter");
  await expect(palette(page)).toBeVisible();
  await expect(page).toHaveURL(/\/topics$/);
});

for (const status of [500, 429, 404] as const) {
  test(`when topics and the graph fail with ${status}, the palette says so and the actions still run`, async ({
    page,
    api,
  }) => {
    await fail(api, "/topics", status);
    await fail(api, "/dashboard", status);
    await api.json("/reviews", EMPTY_REVIEWS);
    await visitMemory(page);
    await openPalette(page);

    await expect(page.getByText(PALETTE_MESSAGE)).toBeVisible();
    await expect(page.getByRole("option", { name: /Start reviews/ })).toBeVisible();
    await search(page).fill("reviews");
    await page.keyboard.press("Enter");
    await expect(page).toHaveURL(/\/review$/);
  });
}

test("when only the topic list fails, the concepts still list with the message", async ({
  page,
  api,
}) => {
  await fail(api, "/topics", 500);
  await api.json("/dashboard", DASHBOARD);
  await visitMemory(page);
  await openPalette(page);

  await expect(page.getByText(PALETTE_MESSAGE)).toBeVisible();
  await search(page).fill("deriv");
  await page.getByRole("option", { name: /Derivatives/ }).click();
  await expect(page).toHaveURL(new RegExp(`/topics/${CALCULUS}\\?concept=${DERIVATIVES}$`));
});

test("Ctrl+K works while the learner is typing in a field", async ({ page, api }) => {
  await api.json("/topics", { items: TOPICS });
  await visitMemory(page);
  await page.getByRole("searchbox", { name: "Search concepts" }).click();
  await page.keyboard.press("Control+k");
  await expect(palette(page)).toBeVisible();
});

test("N starts a new topic from a page", async ({ page, api }) => {
  await api.json("/topics", { items: TOPICS });
  await visitTopics(page);
  await page.keyboard.press("n");
  await expect(page.getByRole("dialog", { name: "New topic" })).toBeVisible();
});

test("N typed in a search field does not open New topic", async ({ page, api }) => {
  await api.json("/topics", { items: TOPICS });
  await visitMemory(page);
  await page.getByRole("searchbox", { name: "Search concepts" }).pressSequentially("n");
  await expect(page.getByRole("searchbox", { name: "Search concepts" })).toHaveValue("n");
  await expect(page.getByRole("dialog", { name: "New topic" })).toHaveCount(0);
});

test("a chord typed in a search field does not navigate, and ? does not list the shortcuts", async ({
  page,
  api,
}) => {
  await api.json("/topics", { items: TOPICS });
  await visitMemory(page);
  const box = page.getByRole("searchbox", { name: "Search concepts" });
  await box.click();
  await page.keyboard.type("g r ?");
  await expect(box).toHaveValue("g r ?");
  await expect(page).toHaveURL(/\/memory$/);
  await expect(help(page)).toHaveCount(0);
});

test("G then D goes to the Dashboard", async ({ page, api }) => {
  await api.json("/topics", { items: TOPICS });
  await visitTopics(page);
  await page.keyboard.press("g");
  await page.keyboard.press("d");
  await expect(page).toHaveURL(/\/$/);
});

test("G then R goes to Review and G then M goes to Memory", async ({ page, api }) => {
  await api.json("/topics", { items: TOPICS });
  await api.json("/reviews", EMPTY_REVIEWS);
  await visitTopics(page);
  await page.keyboard.press("g");
  await page.keyboard.press("r");
  await expect(page).toHaveURL(/\/review$/);
  await expect(page.getByRole("heading", { name: "Review" })).toBeVisible();
  await page.keyboard.press("g");
  await page.keyboard.press("m");
  await expect(page).toHaveURL(/\/memory$/);
});

test("? lists the shortcuts, and Escape closes the list", async ({ page, api }) => {
  await api.json("/topics", { items: TOPICS });
  await visitTopics(page);
  await page.keyboard.press("?");
  await expect(help(page)).toBeVisible();
  await expect(help(page).getByText("Go to Memory")).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(help(page)).toBeHidden();
});

test("typing a chord in the palette's search box does not navigate", async ({ page, api }) => {
  await api.json("/topics", { items: TOPICS });
  await visitTopics(page);
  await openPalette(page);
  await page.keyboard.type("g d");
  await expect(search(page)).toHaveValue("g d");
  await expect(page).toHaveURL(/\/topics$/);
  await expect(palette(page)).toBeVisible();
});

test("a single key typed in the palette search stays in the field", async ({ page, api }) => {
  await api.json("/topics", { items: TOPICS });
  await visitTopics(page);
  await openPalette(page);
  await search(page).pressSequentially("?");
  await expect(search(page)).toHaveValue("?");
  await expect(help(page)).toBeHidden();
});

for (const theme of ["light", "dark"] as const) {
  test(`the palette has no accessibility violations in ${theme} mode`, async ({ page, api }) => {
    await page.addInitScript(
      (value) => window.localStorage.setItem("synapse-theme", value),
      theme,
    );
    await api.json("/topics", { items: TOPICS });
    await api.json("/dashboard", DASHBOARD);
    await visitTopics(page);
    await openPalette(page);
    await expect(page.getByRole("option", { name: /Derivatives/ })).toBeVisible();
    if (theme === "dark") await expect(page.locator("html")).toHaveClass(/dark/);
    else await expect(page.locator("html")).not.toHaveClass(/dark/);

    await expectNoAxeViolations(page);
  });

  test(`the shortcut list has no accessibility violations in ${theme} mode`, async ({
    page,
    api,
  }) => {
    await page.addInitScript(
      (value) => window.localStorage.setItem("synapse-theme", value),
      theme,
    );
    await api.json("/topics", { items: TOPICS });
    await visitTopics(page);
    await page.keyboard.press("?");
    await expect(help(page).getByText("Go to Memory")).toBeVisible();
    if (theme === "dark") await expect(page.locator("html")).toHaveClass(/dark/);
    else await expect(page.locator("html")).not.toHaveClass(/dark/);

    await expectNoAxeViolations(page);
  });
}

test("on a phone the palette and the shortcut list fit the screen", async ({ page, api }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await api.json("/topics", { items: TOPICS });
  await api.json("/dashboard", DASHBOARD);
  await visitTopics(page);

  await openPalette(page);
  const box = await palette(page).boundingBox();
  expect(box).not.toBeNull();
  expect(box!.x).toBeGreaterThanOrEqual(0);
  expect(box!.x + box!.width).toBeLessThanOrEqual(390);
  await expect(page.getByRole("option", { name: /Derivatives/ })).toBeVisible();
  await expectNoAxeViolations(page);

  await page.keyboard.press("Escape");
  await expect(palette(page)).toBeHidden();
  await page.keyboard.press("?");
  const list = await help(page).boundingBox();
  expect(list).not.toBeNull();
  expect(list!.x).toBeGreaterThanOrEqual(0);
  expect(list!.x + list!.width).toBeLessThanOrEqual(390);
  await expect(help(page).getByText("Go to Memory")).toBeVisible();
});
