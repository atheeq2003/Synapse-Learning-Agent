import AxeBuilder from "@axe-core/playwright";
import type { Page, Route } from "@playwright/test";

import { type Api, cors, expect, test } from "./fixtures";

// The Memory page with the API stubbed: search, pages, expanding a row, deleting notes, the
// empty state, the keyboard path and accessibility. States are the API's; the page only shows
// them.

const EIGEN = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa";
const MATRIX = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb";
const NOTE_A = "11111111-1111-4111-8111-111111111111";
const NOTE_B = "22222222-2222-4222-8222-222222222222";

const ITEMS = [
  {
    concept_id: EIGEN,
    name: "Eigenvectors",
    topics: [{ topic_id: "33333333-3333-4333-8333-333333333333", name: "Linear algebra" }],
    state: "learned",
    last_activity: "2026-12-06T10:00:00Z",
    notes: 2,
  },
  {
    concept_id: MATRIX,
    name: "Matrix multiplication",
    topics: [],
    state: "unknown",
    last_activity: "2026-12-05T10:00:00Z",
    notes: 0,
  },
];
/** The page's own alerts; Next.js adds an empty route announcer that also has the alert role. */
const alert = (page: Page) =>
  page.getByRole("alert").filter({ hasText: /\S/ });

const NOTES = [
  {
    id: NOTE_A,
    kind: "misconception",
    text: "Thought eigenvalues are always positive",
    created_at: "2026-12-06T09:00:00Z",
  },
  {
    id: NOTE_B,
    kind: "analogy_worked",
    text: "Arrows that only stretch, never turn",
    created_at: "2026-12-05T09:00:00Z",
  },
];

/** The list answers from `items`, filtered by `q` as the server does. */
async function stubList(api: Api, items: typeof ITEMS = ITEMS) {
  await api.route("/memory*", (route: Route) => {
    const url = new URL(route.request().url());
    const q = (url.searchParams.get("q") ?? "").toLowerCase();
    const found = items.filter((i) => i.name.toLowerCase().includes(q));
    return route.fulfill({
      json: { items: found, next_cursor: null },
      headers: cors(route),
    });
  });
}

async function stubNotes(api: Api) {
  let notes = [...NOTES];
  const deleted: string[] = [];
  await api.route(`/memory/concepts/*/notes`, (route: Route) => {
    if (route.request().method() === "DELETE") {
      const count = notes.length;
      notes = [];
      return route.fulfill({ json: { deleted: count }, headers: cors(route) });
    }
    const forEigen = route.request().url().includes(EIGEN);
    return route.fulfill({ json: { items: forEigen ? notes : [] }, headers: cors(route) });
  });
  await api.route("/memory/notes/*", (route: Route) => {
    const id = new URL(route.request().url()).pathname.split("/").pop() ?? "";
    deleted.push(id);
    notes = notes.filter((n) => n.id !== id);
    return route.fulfill({ status: 204, headers: cors(route) });
  });
  return deleted;
}

test("rows show the concept, topics, state chip and last activity", async ({ page, api }) => {
  await stubList(api);
  await page.goto("/memory");
  await expect(page.getByRole("heading", { name: "Memory", level: 1 })).toBeVisible();
  const rows = page.getByTestId("memory-row");
  await expect(rows).toHaveCount(2);
  await expect(rows.nth(0)).toContainText("Eigenvectors");
  await expect(rows.nth(0)).toContainText("Linear algebra");
  await expect(rows.nth(0).getByTestId("state-chip")).toHaveText("Learned");
  await expect(rows.nth(0).locator("time")).toHaveText("Dec 6, 2026");
  await expect(rows.nth(1).getByTestId("state-chip")).toHaveText("Unknown");
});

test("search asks the API and shows only matching rows", async ({ page, api }) => {
  await stubList(api);
  await page.goto("/memory");
  await expect(page.getByTestId("memory-row")).toHaveCount(2);
  const asked = page.waitForRequest((r) => r.url().includes("q=matrix"));
  await page.getByRole("searchbox", { name: "Search concepts" }).fill("matrix");
  await page.keyboard.press("Enter");
  await asked;
  await expect(page.getByTestId("memory-row")).toHaveCount(1);
  await expect(page.getByTestId("memory-row")).toContainText("Matrix multiplication");
  await expect(page.getByTestId("memory-status")).toHaveText("Searching for matrix.");

  await page.getByRole("searchbox").fill("nothing like it");
  await page.keyboard.press("Enter");
  await expect(page.getByText("No concepts match “nothing like it”.")).toBeVisible();
});

test("Next page and Previous page follow the API's cursor", async ({ page, api }) => {
  await api.route("/memory*", (route: Route) => {
    const second = new URL(route.request().url()).searchParams.get("cursor") === "page-2";
    return route.fulfill({
      json: second
        ? { items: [ITEMS[1]], next_cursor: null }
        : { items: [ITEMS[0]], next_cursor: "page-2" },
      headers: cors(route),
    });
  });
  await page.goto("/memory");
  await expect(page.getByTestId("memory-row")).toContainText("Eigenvectors");
  await page.getByRole("button", { name: "Next page" }).click();
  await expect(page.getByTestId("memory-row")).toContainText("Matrix multiplication");
  await expect(page.getByRole("button", { name: "Next page" })).toBeDisabled();
  await page.getByRole("button", { name: "Previous page" }).click();
  await expect(page.getByTestId("memory-row")).toContainText("Eigenvectors");
});

test("a row expands to its notes, and a note is deleted without a confirm", async ({
  page,
  api,
}) => {
  await stubList(api);
  const deleted = await stubNotes(api);
  await page.goto("/memory");
  await page.getByRole("button", { name: /Eigenvectors/ }).click();
  const notes = page.getByTestId("memory-notes");
  await expect(notes.getByRole("listitem")).toHaveCount(2);
  await expect(notes).toContainText("A misconception");
  await expect(notes).toContainText("Arrows that only stretch, never turn");

  await page.getByRole("button", { name: /Delete note: A misconception/ }).click();
  await expect(page.getByRole("dialog")).toHaveCount(0);
  await expect(notes.getByRole("listitem")).toHaveCount(1);
  await expect(page.getByText("Thought eigenvalues are always positive")).toHaveCount(0);
  await expect(page.getByTestId("memory-status")).toHaveText(
    "Note deleted. The tutor won't use it again.",
  );
  expect(deleted).toEqual([NOTE_A]);
  // Focus stays in the list, on the next note's delete control.
  await expect(page.getByRole("button", { name: /Delete note: An analogy/ })).toBeFocused();
});

test("Delete all notes asks in a plain dialog, then clears the row", async ({ page, api }) => {
  await stubList(api);
  await stubNotes(api);
  await page.goto("/memory");
  await page.getByRole("button", { name: /Eigenvectors/ }).click();
  await page.getByRole("button", { name: "Delete all notes" }).click();
  const dialog = page.getByRole("dialog");
  await expect(dialog).toContainText("Delete all notes on Eigenvectors?");
  await expect(dialog.getByRole("textbox")).toHaveCount(0);
  await dialog.getByRole("button", { name: "Delete notes" }).click();
  await expect(page.getByText("No notes on this concept.")).toBeVisible();
  await expect(page.getByTestId("memory-status")).toHaveText("2 notes deleted.");
});

test("I don't know this uses the map's route and the chip reloads from the API", async ({
  page,
  api,
}) => {
  let after = false;
  await api.route("/memory*", (route: Route) =>
    route.fulfill({
      json: { items: [{ ...ITEMS[0], state: after ? "unknown" : "learned" }], next_cursor: null },
      headers: cors(route),
    }),
  );
  await stubNotes(api);
  await api.route(`/concepts/${EIGEN}/dont-know`, (route: Route) => {
    after = true;
    return route.fulfill({ json: { state: "unknown" }, headers: cors(route) });
  });
  await page.goto("/memory");
  await expect(page.getByTestId("state-chip")).toHaveText("Learned");
  await page.getByRole("button", { name: /Eigenvectors/ }).click();
  await page.getByRole("button", { name: /I don.t know this/ }).click();
  await expect(page.getByTestId("state-chip")).toHaveText("Unknown");
});

test("a new learner sees the empty state", async ({ page }) => {
  await page.goto("/memory");
  await expect(
    page.getByText("Nothing here yet. Your memory fills in as you learn."),
  ).toBeVisible();
});

test("the app rail links to Memory", async ({ page, api }) => {
  await stubList(api);
  await page.goto("/topics");
  await page
    .getByRole("navigation", { name: "Main", exact: true })
    .getByRole("link", { name: "Memory" })
    .click();
  await expect(page).toHaveURL(/\/memory$/);
  await expect(page.getByTestId("memory-row")).toHaveCount(2);
});

test("the keyboard alone searches, expands a row and deletes a note", async ({ page, api }) => {
  await stubList(api);
  const deleted = await stubNotes(api);
  await page.goto("/memory");
  const search = page.getByRole("searchbox", { name: "Search concepts" });
  await expect(page.getByTestId("memory-row")).toHaveCount(2);
  // The rail comes first in the tab order; tab on until the search box has focus.
  for (let i = 0; i < 25; i += 1) {
    await page.keyboard.press("Tab");
    if (await search.evaluate((el) => el === document.activeElement)) break;
  }
  await expect(search).toBeFocused();
  await page.keyboard.type("eigen");
  await page.keyboard.press("Enter");
  await expect(page.getByTestId("memory-row")).toHaveCount(1);

  const toggle = page.getByRole("button", { name: /Eigenvectors/ });
  for (let i = 0; i < 10; i += 1) {
    await page.keyboard.press("Tab");
    if (await toggle.evaluate((el) => el === document.activeElement)) break;
  }
  await expect(toggle).toBeFocused();
  await page.keyboard.press("Enter");
  await expect(toggle).toHaveAttribute("aria-expanded", "true");
  // The notes load after the row opens; the first Tab only reaches the delete control once they
  // are on screen.
  await expect(page.getByTestId("memory-notes").getByRole("listitem")).toHaveCount(2);
  await page.keyboard.press("Tab");
  await expect(page.getByRole("button", { name: /Delete note: A misconception/ })).toBeFocused();
  await page.keyboard.press("Enter");
  await expect(page.getByTestId("memory-notes").getByRole("listitem")).toHaveCount(1);
  expect(deleted).toEqual([NOTE_A]);
});

for (const scheme of ["light", "dark"] as const) {
  test(`the list, an expanded row and the empty state have no axe violations in ${scheme} mode`, async ({
    page,
    api,
  }) => {
    await page.addInitScript(
      (value) => window.localStorage.setItem("synapse-theme", value),
      scheme,
    );
    await stubList(api);
    await stubNotes(api);
    await page.goto("/memory");
    await expect(page.getByTestId("memory-row")).toHaveCount(2);
    if (scheme === "dark") await expect(page.locator("html")).toHaveClass(/dark/);
    else await expect(page.locator("html")).not.toHaveClass(/dark/);
    expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);

    await page.getByRole("button", { name: /Eigenvectors/ }).click();
    await expect(page.getByTestId("memory-notes").getByRole("listitem")).toHaveCount(2);
    expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);

    await stubList(api, []);
    await page.reload();
    await expect(page.getByText("Nothing here yet.")).toBeVisible();
    expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);
  });
}

test("on a narrow screen the rows fit the width and stay usable", async ({ page, api }) => {
  await page.setViewportSize({ width: 360, height: 740 });
  await stubList(api);
  await stubNotes(api);
  await page.goto("/memory");
  const row = page.getByTestId("memory-row").first();
  await expect(row).toContainText("Linear algebra");
  await page.getByRole("button", { name: /Eigenvectors/ }).click();
  await expect(page.getByTestId("memory-notes").getByRole("listitem")).toHaveCount(2);
  const noSideScroll = await page.evaluate(
    () => document.documentElement.scrollWidth <= window.innerWidth,
  );
  expect(noSideScroll).toBe(true);
  const remove = page.getByRole("button", { name: /Delete note: A misconception/ });
  const box = await remove.boundingBox();
  expect(box).not.toBeNull();
  expect(box!.x + box!.width).toBeLessThanOrEqual(360);
});

test("I know this starts the two-question check and leaves the state to the API", async ({
  page,
  api,
}) => {
  const VERIFICATION = "44444444-4444-4444-8444-444444444444";
  const check = (status: string) => ({
    id: VERIFICATION,
    concept_id: EIGEN,
    status,
    chip: status === "dropped" ? null : "Verifying",
    questions: [
      {
        id: "q1",
        level: "recall",
        kind: "mcq",
        stem: "What does an eigenvector keep?",
        options: ["Its direction", "Its length", "Its origin"],
        answered: false,
      },
    ],
  });
  await stubList(api);
  await stubNotes(api);
  const asked: string[] = [];
  await api.route(`/concepts/${EIGEN}/know`, (route: Route) => {
    asked.push(route.request().method());
    return route.fulfill({ json: check("verifying"), headers: cors(route) });
  });
  let dropped = 0;
  await api.route(`/verifications/${VERIFICATION}`, (route: Route) => {
    dropped += route.request().method() === "DELETE" ? 1 : 0;
    return route.fulfill({ json: check("dropped"), headers: cors(route) });
  });
  await page.goto("/memory");
  await page.getByRole("button", { name: /Eigenvectors/ }).click();
  await page.getByRole("button", { name: /I know this/ }).click();
  await expect(page.getByTestId("check-card")).toBeVisible();
  await expect(page.getByText("What does an eigenvector keep?")).toBeVisible();
  expect(asked).toEqual(["POST"]);
  // Claiming to know it changes nothing until the check is graded.
  await expect(page.getByTestId("state-chip").first()).toHaveText("Learned");

  await page.getByRole("button", { name: "Skip check" }).first().click();
  await expect(page.getByText("Check skipped. Nothing changed.")).toBeVisible();
  expect(dropped).toBe(1);
});

test.describe("when the API fails", () => {
  test("a 500 on the list shows a plain error, and Try again loads it", async ({ page, api }) => {
    let fail = true;
    await api.route("/memory*", (route: Route) =>
      fail
        ? route.fulfill({
            status: 500,
            contentType: "application/problem+json",
            headers: cors(route),
            body: JSON.stringify({ code: "internal_error", title: "Internal error", status: 500 }),
          })
        : route.fulfill({ json: { items: ITEMS, next_cursor: null }, headers: cors(route) }),
    );
    await page.goto("/memory");
    await expect(alert(page)).toHaveText("Something went wrong. Try again.");
    await expect(page.getByTestId("memory-row")).toHaveCount(0);
    await expect(page.getByText("Nothing here yet.")).toHaveCount(0);

    fail = false;
    await page.getByRole("button", { name: "Try again" }).click();
    await expect(page.getByTestId("memory-row")).toHaveCount(2);
    await expect(alert(page)).toHaveCount(0);
  });

  test("a 429 says how long to wait", async ({ page, api }) => {
    await api.route("/memory*", (route: Route) =>
      route.fulfill({
        status: 429,
        contentType: "application/problem+json",
        headers: cors(route, { "retry-after": "30" }),
        body: JSON.stringify({ code: "rate_limited", title: "Too many requests", status: 429 }),
      }),
    );
    await page.goto("/memory");
    await expect(page.getByText("Too many attempts. Try again in 30 seconds.")).toBeVisible();
    await expect(page.getByRole("button", { name: "Try again" })).toBeVisible();
  });

  test("a 404 on delete keeps the note and shows a message", async ({ page, api }) => {
    await stubList(api);
    await stubNotes(api);
    await api.route("/memory/notes/*", (route: Route) =>
      route.fulfill({
        status: 404,
        contentType: "application/problem+json",
        headers: cors(route),
        body: JSON.stringify({ code: "not_found", title: "Not found", status: 404 }),
      }),
    );
    await page.goto("/memory");
    await page.getByRole("button", { name: /Eigenvectors/ }).click();
    await page.getByRole("button", { name: /Delete note: A misconception/ }).click();
    const notes = page.getByTestId("memory-notes");
    await expect(alert(page)).toHaveText("Something went wrong. Try again.");
    await expect(notes.getByRole("listitem")).toHaveCount(2);
    await expect(page.getByText("Thought eigenvalues are always positive")).toBeVisible();
    await expect(page.getByTestId("memory-status")).toHaveText("");
    // The controls are usable again after the failure.
    await expect(page.getByRole("button", { name: /Delete note: A misconception/ })).toBeEnabled();
  });

  test("a failed notes load shows the error inside the row", async ({ page, api }) => {
    await stubList(api);
    await api.json(
      "/memory/concepts/*/notes",
      { code: "internal_error", title: "Internal error", status: 500 },
      500,
    );
    await page.goto("/memory");
    await page.getByRole("button", { name: /Eigenvectors/ }).click();
    await expect(alert(page)).toHaveText("Something went wrong. Try again.");
    await expect(page.getByTestId("memory-notes")).toHaveCount(0);
    await expect(page.getByText("Loading notes…")).toHaveCount(0);
  });
});

test("Esc closes the Delete all dialog without deleting, and focus goes back", async ({
  page,
  api,
}) => {
  await stubList(api);
  await stubNotes(api);
  let deletedAll = false;
  await api.route(`/memory/concepts/*/notes`, (route: Route) => {
    if (route.request().method() === "DELETE") deletedAll = true;
    return route.fallback();
  });
  await page.goto("/memory");
  await page.getByRole("button", { name: /Eigenvectors/ }).click();
  const deleteAll = page.getByRole("button", { name: "Delete all notes" });
  await deleteAll.focus();
  await page.keyboard.press("Enter");
  await expect(page.getByRole("dialog")).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(page.getByRole("dialog")).toHaveCount(0);
  await expect(deleteAll).toBeFocused();
  await expect(page.getByTestId("memory-notes").getByRole("listitem")).toHaveCount(2);
  expect(deletedAll).toBe(false);
});

test("Close collapses the row and puts focus back on its toggle", async ({ page, api }) => {
  await stubList(api);
  await stubNotes(api);
  await page.goto("/memory");
  const toggle = page.getByRole("button", { name: /Eigenvectors/ });
  await toggle.click();
  await expect(toggle).toHaveAttribute("aria-expanded", "true");
  await page.getByRole("button", { name: "Close" }).click();
  await expect(toggle).toHaveAttribute("aria-expanded", "false");
  await expect(page.getByTestId("memory-notes")).toHaveCount(0);
  await expect(toggle).toBeFocused();
});

test("deleting the last note moves focus to the notes heading", async ({ page, api }) => {
  await stubList(api);
  await stubNotes(api);
  await page.goto("/memory");
  await page.getByRole("button", { name: /Eigenvectors/ }).click();
  await page.getByRole("button", { name: /Delete note: A misconception/ }).click();
  await page.getByRole("button", { name: /Delete note: An analogy/ }).click();
  await expect(page.getByText("No notes on this concept.")).toBeVisible();
  await expect(page.getByRole("heading", { name: "Notes on Eigenvectors" })).toBeFocused();
  await expect(page.getByRole("button", { name: /Eigenvectors\s*, 0 notes/ })).toBeVisible();
});

test.describe("with reduced motion", () => {
  test.use({ reducedMotion: "reduce" });

  test("expanding a row, deleting and the dialog run with no animation", async ({
    page,
    api,
  }) => {
    await stubList(api);
    await stubNotes(api);
    await page.goto("/memory");
    expect(await page.evaluate(() => matchMedia("(prefers-reduced-motion: reduce)").matches)).toBe(
      true,
    );
    // Colour fades on hover are fine; nothing may move, grow or slide.
    const running = () =>
      page.evaluate(() => {
        const moving = /transform|translate|scale|rotate|height|width|top|left|right|bottom|margin|all/;
        return document.getAnimations().filter((a) => {
          if ("transitionProperty" in a) return moving.test(String(a.transitionProperty));
          const frames = a.effect instanceof KeyframeEffect ? a.effect.getKeyframes() : [];
          return frames.some((f) => Object.keys(f).some((k) => moving.test(k)));
        }).length;
      });
    await page.getByRole("button", { name: /Eigenvectors/ }).click();
    await expect(page.getByTestId("memory-notes").getByRole("listitem")).toHaveCount(2);
    expect(await running()).toBe(0);
    await page.getByRole("button", { name: "Delete all notes" }).click();
    await expect(page.getByRole("dialog")).toBeVisible();
    expect(await running()).toBe(0);
    await page.getByRole("button", { name: "Cancel" }).click();
    await expect(page.getByRole("dialog")).toHaveCount(0);
    await page.getByRole("button", { name: /Delete note: A misconception/ }).click();
    await expect(page.getByTestId("memory-notes").getByRole("listitem")).toHaveCount(1);
    expect(await running()).toBe(0);
  });
});
