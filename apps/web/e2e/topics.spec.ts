import AxeBuilder from "@axe-core/playwright";

import { expect, test } from "./fixtures";

// The Topics list with the API stubbed: what it shows, how it opens a map, and that it can be
// used from the keyboard. The counts are the API's; the page only draws them.

const NEWER = "11111111-1111-4111-8111-111111111111";
const OLDER = "22222222-2222-4222-8222-222222222222";
const BUILDING = "33333333-3333-4333-8333-333333333333";

const ITEMS = [
  {
    topic_id: NEWER,
    concept_id: "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
    name: "Python",
    created_at: "2026-12-05T10:00:00Z",
    map_ready: true,
    counts: { learned: 3, fading: 1, learning: 2, unknown: 4, total: 10 },
  },
  {
    topic_id: OLDER,
    concept_id: "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb",
    name: "Calculus",
    created_at: "2026-12-04T10:00:00Z",
    map_ready: true,
    counts: { learned: 0, fading: 0, learning: 0, unknown: 6, total: 6 },
  },
  {
    topic_id: BUILDING,
    concept_id: "cccccccc-cccc-4ccc-8ccc-cccccccccccc",
    name: "Graph theory",
    created_at: "2026-12-03T10:00:00Z",
    map_ready: false,
    counts: { learned: 0, fading: 0, learning: 0, unknown: 0, total: 0 },
  },
];

test("lists each topic newest first with its counts and a note for a map still building", async ({
  page,
  api,
}) => {
  await api.json("/topics", { items: ITEMS });
  await page.goto("/topics");

  await expect(page.getByRole("heading", { name: "Topics" })).toBeVisible();
  const rows = page
    .getByRole("main")
    .getByRole("listitem")
    .filter({ has: page.getByRole("link") });
  await expect(rows).toHaveCount(3);
  await expect(rows.nth(0)).toContainText("Python");
  await expect(rows.nth(1)).toContainText("Calculus");
  await expect(rows.nth(0).getByRole("img")).toHaveAccessibleName(
    "Learned 3, Fading 1, Learning 2, Unknown 4",
  );
  await expect(rows.nth(0)).toContainText("3 Learned");
  await expect(rows.nth(0)).toContainText("4 Unknown");
  await expect(rows.nth(2)).toContainText("The map is still being built.");
  await expect(rows.nth(2).getByRole("img")).toHaveCount(0);
});

test("a click opens the topic map", async ({ page, api }) => {
  await api.json("/topics", { items: ITEMS });
  await page.goto("/topics");
  await page.getByRole("link", { name: /Calculus/ }).click();
  await expect(page).toHaveURL(new RegExp(`/topics/${OLDER}$`));
});

test("the keyboard reaches a topic and Enter opens its map", async ({
  page,
  api,
}) => {
  await api.json("/topics", { items: ITEMS });
  await page.goto("/topics");
  const first = page.getByRole("link", { name: /Python/ });
  await expect(first).toBeVisible();
  // The rail comes first in the tab order; tab on until the first topic has focus.
  for (let i = 0; i < 20; i += 1) {
    await page.keyboard.press("Tab");
    if (await first.evaluate((el) => el === document.activeElement)) break;
  }
  await expect(first).toBeFocused();
  await page.keyboard.press("Enter");
  await expect(page).toHaveURL(new RegExp(`/topics/${NEWER}$`));
});

test("the app rail links to the Topics list", async ({ page, api }) => {
  await api.json("/topics", { items: ITEMS });
  await page.goto("/settings");
  await page
    .getByRole("navigation", { name: "Main", exact: true })
    .getByRole("link", { name: "Topics" })
    .click();
  await expect(page).toHaveURL(/\/topics$/);
  await expect(page.getByRole("link", { name: /Python/ })).toBeVisible();
});

test("a learner with no topics sees the empty state", async ({ page }) => {
  await page.goto("/topics");
  await expect(
    page.getByText("No topics yet. Start with one you want to learn."),
  ).toBeVisible();
  await expect(
    page.getByRole("main").getByRole("button", { name: "New topic" }),
  ).toBeVisible();
});

test("a failed load says so and Try again loads the list", async ({
  page,
  api,
}) => {
  let calls = 0;
  await api.route("/topics", (route) => {
    calls += 1;
    if (calls === 1) return route.abort("connectionrefused");
    return route.fulfill({
      json: { items: ITEMS },
      headers: {
        "access-control-allow-origin": route.request().headers().origin ?? "*",
        "access-control-allow-credentials": "true",
      },
    });
  });
  await page.goto("/topics");
  await expect(page.getByRole("main").getByRole("alert")).toContainText(
    "Can't reach Synapse",
  );
  await page.getByRole("button", { name: "Try again" }).click();
  await expect(page.getByRole("link", { name: /Python/ })).toBeVisible();
});

test("each bar segment carries its count and the empty ones are left out", async ({
  page,
  api,
}) => {
  await api.json("/topics", { items: ITEMS });
  await page.goto("/topics");
  const python = page.getByRole("link", { name: /Python/ });
  await expect(python.locator("[title]")).toHaveCount(4);
  await expect(python.locator('[title="Learned: 3"]')).toBeVisible();
  await expect(python.locator('[title="Unknown: 4"]')).toBeVisible();
  const calculus = page.getByRole("link", { name: /Calculus/ });
  await expect(calculus.locator("[title]")).toHaveCount(1);
  await expect(calculus.locator('[title="Unknown: 6"]')).toBeVisible();
});

for (const scheme of ["light", "dark"] as const) {
  test(`the list and the empty state have no axe violations in ${scheme} mode`, async ({
    page,
    api,
  }) => {
    await page.addInitScript(
      (value) => window.localStorage.setItem("synapse-theme", value),
      scheme,
    );
    await api.json("/topics", { items: ITEMS });
    await page.goto("/topics");
    await expect(page.getByRole("link", { name: /Python/ })).toBeVisible();
    if (scheme === "dark") {
      await expect(page.locator("html")).toHaveClass(/dark/);
    } else {
      await expect(page.locator("html")).not.toHaveClass(/dark/);
    }
    expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);

    await api.json("/topics", { items: [] });
    await page.reload();
    await expect(page.getByText("No topics yet.")).toBeVisible();
    expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);
  });
}

test("on a narrow screen the rows fit the width and stay readable", async ({
  page,
  api,
}) => {
  await page.setViewportSize({ width: 360, height: 740 });
  await api.json("/topics", { items: ITEMS });
  await page.goto("/topics");
  const python = page.getByRole("link", { name: /Python/ });
  await expect(python).toBeVisible();
  await expect(python).toContainText("4 Unknown");
  const noSideScroll = await page.evaluate(
    () => document.documentElement.scrollWidth <= window.innerWidth,
  );
  expect(noSideScroll).toBe(true);
  const box = await python.boundingBox();
  expect(box).not.toBeNull();
  expect(box!.x).toBeGreaterThanOrEqual(0);
  expect(box!.x + box!.width).toBeLessThanOrEqual(360);
  await python.click();
  await expect(page).toHaveURL(new RegExp(`/topics/${NEWER}$`));
});
