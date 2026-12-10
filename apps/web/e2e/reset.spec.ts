import AxeBuilder from "@axe-core/playwright";
import type { Page, Route } from "@playwright/test";

import { type Api, cors, expect, test } from "./fixtures";

// "Delete memory" on the Memory page, with the API stubbed: the typed-word dialog, the reset
// running, then done (the list is empty) or failed (the page says so and offers another try).
// Cancelling, keyboard use and accessibility in both colour schemes are covered too.

const RESET_ID = "dddddddd-dddd-4ddd-8ddd-dddddddddddd";
const CREATED = "2026-12-08T10:00:00Z";
const EMPTY_TEXT = "Nothing here yet. Your memory fills in as you learn.";
const ITEM = {
  concept_id: "eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeee",
  name: "Gradient descent",
  topics: [],
  state: "learned",
  last_activity: "2026-12-07T10:00:00Z",
  notes: 1,
};

/** The page's own alerts; Next.js adds an empty route announcer that also has the alert role. */
const alert = (page: Page) => page.getByRole("alert").filter({ hasText: /\S/ });

/** The memory list: one row until the reset is done, then empty. */
async function stubList(api: Api, isReset: () => boolean) {
  await api.route("/memory*", (route: Route) =>
    route.request().method() === "GET"
      ? route.fulfill({
          json: { items: isReset() ? [] : [ITEM], next_cursor: null },
          headers: cors(route),
        })
      : route.fallback(),
  );
}

/** The POST that starts the reset, answered as queued. Records each request body. */
async function stubStart(api: Api, bodies: unknown[]) {
  await api.route("/memory/reset", (route: Route) => {
    if (route.request().method() !== "POST") return route.fallback();
    bodies.push(route.request().postDataJSON());
    return route.fulfill({
      status: 202,
      json: {
        id: RESET_ID,
        status: "queued",
        created_at: CREATED,
        ended_at: null,
      },
      headers: cors(route),
    });
  });
}

/** The reset's status: queued on the first poll, then `final`. */
async function stubStatus(
  api: Api,
  final: "done" | "failed",
  onFinal?: () => void,
) {
  let polls = 0;
  await api.route(`/memory/reset/${RESET_ID}`, (route: Route) => {
    polls += 1;
    const ended = polls > 1;
    if (ended) onFinal?.();
    return route.fulfill({
      json: {
        id: RESET_ID,
        status: ended ? final : "queued",
        created_at: CREATED,
        ended_at: ended ? "2026-12-08T10:00:05Z" : null,
      },
      headers: cors(route),
    });
  });
}

async function openDialog(page: Page) {
  await page.getByRole("button", { name: "Delete memory" }).click();
  const dialog = page.getByRole("dialog");
  await expect(dialog).toBeVisible();
  return dialog;
}

test("typing delete starts the reset, shows it running, then done with an empty list", async ({
  page,
  api,
}) => {
  let reset = false;
  const bodies: unknown[] = [];
  await stubList(api, () => reset);
  await stubStart(api, bodies);
  await stubStatus(api, "done", () => (reset = true));

  await page.goto("/memory");
  await expect(page.getByText("Gradient descent")).toBeVisible();
  const dialog = await openDialog(page);
  await expect(dialog).toContainText("every concept state");
  await expect(dialog).toContainText("Your account and its login stay");

  const confirm = dialog.getByRole("button", { name: "Delete my memory" });
  const field = dialog.getByLabel(/to confirm/);
  await expect(confirm).toBeDisabled();
  await field.fill("Delete");
  await expect(confirm).toBeDisabled();
  await field.fill("delete");
  await expect(confirm).toBeEnabled();
  await confirm.click();

  await expect(page.getByText("Deleting your memory…")).toBeVisible();
  await expect(page.getByRole("dialog")).toHaveCount(0);
  await expect(
    page.getByText(
      "Your memory was deleted. Every concept is back to Unknown.",
    ),
  ).toBeVisible();
  await expect(page.getByText(EMPTY_TEXT)).toBeVisible();
  await expect(page.getByText("Gradient descent")).toHaveCount(0);

  expect(bodies).toHaveLength(1);
  const body = bodies[0] as { confirm: string; idempotency_key: string };
  expect(body.confirm).toBe("delete");
  expect(body.idempotency_key.length).toBeGreaterThanOrEqual(8);
});

test("a failed reset says it didn't finish and offers another try", async ({
  page,
  api,
}) => {
  await stubList(api, () => false);
  await stubStart(api, []);
  await stubStatus(api, "failed");

  await page.goto("/memory");
  const dialog = await openDialog(page);
  await dialog.getByLabel(/to confirm/).fill("delete");
  await dialog.getByRole("button", { name: "Delete my memory" }).click();

  await expect(alert(page)).toHaveText("The reset didn't finish. Try again.");
  await expect(page.getByRole("button", { name: "Try again" })).toBeEnabled();
  await expect(page.getByText("Gradient descent")).toBeVisible();
});

test("cancelling closes the dialog and sends nothing", async ({
  page,
  api,
}) => {
  const bodies: unknown[] = [];
  await stubList(api, () => false);
  await stubStart(api, bodies);

  await page.goto("/memory");
  const dialog = await openDialog(page);
  await dialog.getByLabel(/to confirm/).fill("delete");
  await dialog.getByRole("button", { name: "Cancel" }).click();
  await expect(page.getByRole("dialog")).toHaveCount(0);
  await expect(
    page.getByRole("button", { name: "Delete memory" }),
  ).toBeFocused();
  expect(bodies).toEqual([]);
});

test("the reset is confirmed with the keyboard alone", async ({
  page,
  api,
}) => {
  let reset = false;
  const bodies: unknown[] = [];
  await stubList(api, () => reset);
  await stubStart(api, bodies);
  await stubStatus(api, "done", () => (reset = true));

  await page.goto("/memory");
  const button = page.getByRole("button", { name: "Delete memory" });
  for (let i = 0; i < 60; i += 1) {
    await page.keyboard.press("Tab");
    if (await button.evaluate((el) => el === document.activeElement)) break;
  }
  await expect(button).toBeFocused();
  await page.keyboard.press("Enter");
  const field = page.getByRole("dialog").getByLabel(/to confirm/);
  await expect(field).toBeFocused();
  await page.keyboard.type("delete");
  await page.keyboard.press("Enter");
  await expect(page.getByText(EMPTY_TEXT)).toBeVisible();
  expect(bodies).toHaveLength(1);
});

for (const scheme of ["light", "dark"] as const) {
  test(`the delete memory dialog has no axe violations in ${scheme} mode`, async ({
    page,
    api,
  }) => {
    await page.addInitScript(
      (value) => window.localStorage.setItem("synapse-theme", value),
      scheme,
    );
    await stubList(api, () => false);

    await page.goto("/memory");
    if (scheme === "dark")
      await expect(page.locator("html")).toHaveClass(/dark/);
    else await expect(page.locator("html")).not.toHaveClass(/dark/);

    await openDialog(page);
    await page
      .getByRole("dialog")
      .getByLabel(/to confirm/)
      .fill("delete");
    expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);
  });
}

test("Esc closes the dialog without starting a reset, and focus returns to the button", async ({
  page,
  api,
}) => {
  const bodies: unknown[] = [];
  await stubList(api, () => false);
  await stubStart(api, bodies);

  await page.goto("/memory");
  const dialog = await openDialog(page);
  await dialog.getByLabel(/to confirm/).fill("delete");
  await expect(
    dialog.getByRole("button", { name: "Delete my memory" }),
  ).toBeEnabled();
  await page.keyboard.press("Escape");
  await expect(page.getByRole("dialog")).toHaveCount(0);
  await expect(
    page.getByRole("button", { name: "Delete memory" }),
  ).toBeFocused();
  await expect(page.getByText(EMPTY_TEXT)).toHaveCount(0);
  expect(bodies).toEqual([]);
  await expect(page.getByText("Gradient descent")).toBeVisible();
});

test("a 429 on start says how long to wait and starts no reset", async ({
  page,
  api,
}) => {
  const bodies: unknown[] = [];
  await stubList(api, () => false);
  await api.route("/memory/reset", (route: Route) => {
    if (route.request().method() !== "POST") return route.fallback();
    bodies.push(route.request().postDataJSON());
    return route.fulfill({
      status: 429,
      contentType: "application/problem+json",
      headers: cors(route, { "retry-after": "30" }),
      body: JSON.stringify({
        code: "rate_limited",
        title: "Too many requests",
        status: 429,
      }),
    });
  });

  await page.goto("/memory");
  const dialog = await openDialog(page);
  await dialog.getByLabel(/to confirm/).fill("delete");
  await dialog.getByRole("button", { name: "Delete my memory" }).click();

  await expect(dialog.getByRole("alert")).toHaveText(
    "Too many attempts. Try again in 30 seconds.",
  );
  // The dialog stays open so the learner can wait and confirm again.
  await expect(dialog).toBeVisible();
  await expect(page.getByText("Deleting your memory…")).toHaveCount(0);
  await expect(page.getByText("Gradient descent")).toBeVisible();
  expect(bodies).toHaveLength(1);
});

test("on a narrow screen the button and the confirm dialog fit and the reset still works", async ({
  page,
  api,
}) => {
  await page.setViewportSize({ width: 360, height: 740 });
  let reset = false;
  const bodies: unknown[] = [];
  await stubList(api, () => reset);
  await stubStart(api, bodies);
  await stubStatus(api, "done", () => (reset = true));

  await page.goto("/memory");
  const button = page.getByRole("button", { name: "Delete memory" });
  await expect(button).toBeVisible();
  const buttonBox = await button.boundingBox();
  expect(buttonBox).not.toBeNull();
  expect(buttonBox!.x + buttonBox!.width).toBeLessThanOrEqual(360);

  const dialog = await openDialog(page);
  const dialogBox = await dialog.boundingBox();
  expect(dialogBox).not.toBeNull();
  expect(dialogBox!.x).toBeGreaterThanOrEqual(0);
  expect(dialogBox!.x + dialogBox!.width).toBeLessThanOrEqual(360);
  const confirm = dialog.getByRole("button", { name: "Delete my memory" });
  await dialog.getByLabel(/to confirm/).fill("delete");
  await confirm.scrollIntoViewIfNeeded();
  const confirmBox = await confirm.boundingBox();
  expect(confirmBox!.x + confirmBox!.width).toBeLessThanOrEqual(360);
  await confirm.click();

  await expect(page.getByText(EMPTY_TEXT)).toBeVisible();
  const noSideScroll = await page.evaluate(
    () => document.documentElement.scrollWidth <= window.innerWidth,
  );
  expect(noSideScroll).toBe(true);
  expect(bodies).toHaveLength(1);
});
