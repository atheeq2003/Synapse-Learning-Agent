import AxeBuilder from "@axe-core/playwright";
import type { Page, Route } from "@playwright/test";

import { type Api, cors, expect, INSTANCE, test } from "./fixtures";

// The states `reminders.spec.ts` leaves out: failures (500, 429, 404) on load and on save, a retry
// after a failed save, keyboard use, an empty (off) state, a refused or missing unsubscribe link,
// both colour schemes and the narrow layout. The API is stubbed; any `/v1` call not stubbed fails.

const REMINDERS_ON = { ...INSTANCE, flags: { ...INSTANCE.flags, email: true, reminders: true } };
// An obvious fake, never a working signed link.
const FAKE_TOKEN = "00000000-0000-7000-8000-000000000001.0000fakefake";
const ON_LABEL = "Send me a reminder when reviews are due";
const HOUR_LABEL = "Reminder time";
const SAVE = "Save reminders";
const GENERIC = "Something went wrong. Try again.";
const UNSUBSCRIBE_INVALID = "This link is not valid. Turn reminders off in Settings instead.";

type Stored = { enabled: boolean; hour: number; timezone: string };
type Failure = { status: number; code: string; retryAfter?: number };

const STORED: Stored = { enabled: true, hour: 8, timezone: "UTC" };

/** A problem answer, with `Retry-After` when the failure is a rate limit. */
function fail(route: Route, failure: Failure) {
  const headers = cors(route, failure.retryAfter === undefined ? {} : { "retry-after": String(failure.retryAfter) });
  return route.fulfill({
    status: failure.status,
    contentType: "application/problem+json",
    headers,
    body: JSON.stringify({ type: "about:blank", title: failure.code, status: failure.status, code: failure.code }),
  });
}

/** `GET` and `PATCH /v1/reminders` from a small in-memory store. `get` fails every load; `save`
 *  fails the next saves in order, then the store answers and keeps what was saved. */
async function stubReminders(api: Api, options: { stored?: Stored; get?: Failure; save?: Failure[] } = {}) {
  let stored = options.stored ?? STORED;
  const saves: Record<string, unknown>[] = [];
  const failures = [...(options.save ?? [])];
  await api.route("/reminders", (route: Route) => {
    const request = route.request();
    if (request.method() === "GET") {
      if (options.get) return fail(route, options.get);
      return route.fulfill({ json: stored, headers: cors(route) });
    }
    if (request.method() === "PATCH") {
      const body = request.postDataJSON() as Record<string, unknown>;
      saves.push(body);
      const next = failures.shift();
      if (next) return fail(route, next);
      stored = { ...stored, ...body } as Stored;
      return route.fulfill({ json: stored, headers: cors(route) });
    }
    return route.fallback();
  });
  return { saves };
}

/** `POST /v1/reminders/unsubscribe`, answered with a 204 or with a failure. */
async function stubUnsubscribe(api: Api, failure?: Failure) {
  const calls: unknown[] = [];
  await api.route("/reminders/unsubscribe", (route: Route) => {
    if (route.request().method() !== "POST") return route.fallback();
    calls.push(route.request().postDataJSON());
    if (failure) return fail(route, failure);
    return route.fulfill({ status: 204, headers: cors(route), body: "" });
  });
  return { calls };
}

/** The error notices on the page. Next.js keeps its own empty `role="alert"` announcer; it is not one. */
function notices(page: Page) {
  return page.locator('[role="alert"]:not(#__next-route-announcer__)');
}

/** No horizontal scrolling: the page is no wider than the screen. */
async function expectFitsScreen(page: Page) {
  const overflow = await page.evaluate(
    () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
  );
  expect(overflow).toBeLessThanOrEqual(0);
}

function setScheme(page: Page, scheme: "light" | "dark") {
  return page.addInitScript((value) => window.localStorage.setItem("synapse-theme", value), scheme);
}

test.describe("Settings → Reminders", () => {
  test.beforeEach(async ({ api }) => {
    await api.json("/instance", REMINDERS_ON);
  });

  test("a saved 'off' shows the switch off and the hour disabled, and Save stays usable", async ({ page, api }) => {
    const { saves } = await stubReminders(api, { stored: { enabled: false, hour: 8, timezone: "UTC" } });
    await page.goto("/settings/reminders");

    await expect(page.getByLabel(ON_LABEL)).not.toBeChecked();
    await expect(page.getByLabel(HOUR_LABEL)).toBeDisabled();
    await expect(page.getByRole("button", { name: SAVE })).toBeEnabled();
    expect(saves).toEqual([]);
  });

  for (const failure of [
    { status: 500, code: "internal_error" },
    { status: 404, code: "not_found" },
  ] as const) {
    test(`a ${failure.status} on load says so and keeps Save disabled`, async ({ page, api }) => {
      await stubReminders(api, { get: failure });
      await page.goto("/settings/reminders");

      await expect(notices(page)).toHaveText(GENERIC);
      await expect(page.getByRole("button", { name: SAVE })).toBeDisabled();
    });
  }

  test("a 429 on load shows the wait from Retry-After", async ({ page, api }) => {
    await stubReminders(api, { get: { status: 429, code: "rate_limited", retryAfter: 30 } });
    await page.goto("/settings/reminders");

    await expect(notices(page)).toHaveText("Too many attempts. Try again in 30 seconds.");
    await expect(page.getByRole("button", { name: SAVE })).toBeDisabled();
  });

  test("a 500 on save keeps the learner's change, says so, and a retry saves", async ({ page, api }) => {
    const { saves } = await stubReminders(api, { save: [{ status: 500, code: "internal_error" }] });
    await page.goto("/settings/reminders");

    await page.getByLabel(ON_LABEL).uncheck();
    await page.getByRole("button", { name: SAVE }).click();
    await expect(notices(page)).toHaveText(GENERIC);
    await expect(page.getByLabel(ON_LABEL)).not.toBeChecked();
    await expect(page.getByText("Saved.")).toHaveCount(0);

    await page.getByRole("button", { name: SAVE }).click();
    await expect(page.getByText("Saved.")).toBeVisible();
    await expect(notices(page)).toHaveCount(0);
    expect(saves).toHaveLength(2);
    expect(saves[1]).toMatchObject({ enabled: false });
  });

  test("a 429 on save shows the wait and keeps the chosen hour", async ({ page, api }) => {
    const { saves } = await stubReminders(api, {
      save: [{ status: 429, code: "rate_limited", retryAfter: 30 }],
    });
    await page.goto("/settings/reminders");

    await page.getByLabel(HOUR_LABEL).selectOption("21");
    await page.getByRole("button", { name: SAVE }).click();
    await expect(notices(page)).toHaveText("Too many attempts. Try again in 30 seconds.");
    await expect(page.getByLabel(HOUR_LABEL)).toHaveValue("21");
    expect(saves).toHaveLength(1);
  });

  test("a 404 on save says so and keeps the chosen hour", async ({ page, api }) => {
    await stubReminders(api, { save: [{ status: 404, code: "not_found" }] });
    await page.goto("/settings/reminders");

    await page.getByLabel(HOUR_LABEL).selectOption("6");
    await page.getByRole("button", { name: SAVE }).click();
    await expect(notices(page)).toHaveText(GENERIC);
    await expect(page.getByLabel(HOUR_LABEL)).toHaveValue("6");
    await expect(page.getByText("Saved.")).toHaveCount(0);
  });

  test("the form works from the keyboard: Space switches off, the hour is skipped, Enter saves", async ({
    page,
    api,
  }) => {
    const { saves } = await stubReminders(api);
    await page.goto("/settings/reminders");

    await page.getByLabel(ON_LABEL).focus();
    await page.keyboard.press("Space");
    await expect(page.getByLabel(ON_LABEL)).not.toBeChecked();
    await expect(page.getByLabel(HOUR_LABEL)).toBeDisabled();

    // A disabled select takes no focus, so Tab goes straight to Save.
    await page.keyboard.press("Tab");
    await expect(page.getByRole("button", { name: SAVE })).toBeFocused();
    await page.keyboard.press("Enter");

    await expect(page.getByText("Saved.")).toBeVisible();
    expect(saves).toHaveLength(1);
    expect(saves[0]).toMatchObject({ enabled: false });
  });

  test("the hour can be picked from the keyboard", async ({ page, api }) => {
    const { saves } = await stubReminders(api);
    await page.goto("/settings/reminders");

    await page.getByLabel(HOUR_LABEL).focus();
    await page.keyboard.type("18");
    await expect(page.getByLabel(HOUR_LABEL)).toHaveValue("18");
    await page.keyboard.press("Tab");
    await expect(page.getByRole("button", { name: SAVE })).toBeFocused();
    await page.keyboard.press("Enter");

    await expect(page.getByText("Saved.")).toBeVisible();
    expect(saves[0]).toMatchObject({ enabled: true, hour: 18 });
  });

  test("the empty state text names the instance rule when reminders are off there", async ({ page, api }) => {
    await api.json("/instance", INSTANCE);
    await page.goto("/settings/reminders");

    await expect(page.getByText("Review reminders are not available on this instance.")).toBeVisible();
    await expect(page.getByRole("button", { name: SAVE })).toHaveCount(0);
    await expect(notices(page)).toHaveCount(0);
  });

  for (const scheme of ["light", "dark"] as const) {
    test(`the Reminders form has no axe violations in ${scheme} mode`, async ({ page, api }) => {
      await setScheme(page, scheme);
      await stubReminders(api);
      await page.goto("/settings/reminders");
      if (scheme === "dark") await expect(page.locator("html")).toHaveClass(/dark/);
      else await expect(page.locator("html")).not.toHaveClass(/dark/);

      await expect(page.getByLabel(HOUR_LABEL)).toHaveValue("8");
      const results = await new AxeBuilder({ page }).withTags(["wcag2a", "wcag2aa"]).analyze();
      expect(results.violations).toEqual([]);
    });
  }

  test.describe("on a narrow screen", () => {
    test.use({ viewport: { width: 360, height: 740 } });

    test("the form fits the width and a save still works", async ({ page, api }) => {
      const { saves } = await stubReminders(api);
      await page.goto("/settings/reminders");

      await expect(page.getByLabel(HOUR_LABEL)).toBeVisible();
      await expect(page.getByRole("button", { name: SAVE })).toBeVisible();
      await expectFitsScreen(page);

      await page.getByLabel(HOUR_LABEL).selectOption("20");
      await page.getByRole("button", { name: SAVE }).click();
      await expect(page.getByText("Saved.")).toBeVisible();
      expect(saves[0]).toMatchObject({ hour: 20 });
    });
  });
});

test.describe("the unsubscribe link", () => {
  test("a link with no token says it is not valid and makes no call", async ({ page, api }) => {
    const { calls } = await stubUnsubscribe(api);
    await page.goto("/unsubscribe");

    await expect(page.getByText(UNSUBSCRIBE_INVALID)).toBeVisible();
    expect(calls).toEqual([]);
  });

  test("a refused link says it is not valid and does not claim reminders are off", async ({ page, api }) => {
    await stubUnsubscribe(api, { status: 400, code: "reminder_link_invalid" });
    await page.goto(`/unsubscribe?token=${FAKE_TOKEN}`);

    await expect(notices(page)).toHaveText(UNSUBSCRIBE_INVALID);
    await expect(page.getByText(/Reminders are off/)).toHaveCount(0);
  });

  for (const failure of [
    { status: 500, code: "internal_error" },
    { status: 404, code: "not_found" },
  ] as const) {
    test(`a ${failure.status} on unsubscribe says so and does not claim reminders are off`, async ({ page, api }) => {
      await stubUnsubscribe(api, failure);
      await page.goto(`/unsubscribe?token=${FAKE_TOKEN}`);

      await expect(notices(page)).toHaveText(GENERIC);
      await expect(page.getByText(/Reminders are off/)).toHaveCount(0);
    });
  }

  test("a 429 on unsubscribe shows the wait from Retry-After", async ({ page, api }) => {
    await stubUnsubscribe(api, { status: 429, code: "rate_limited", retryAfter: 60 });
    await page.goto(`/unsubscribe?token=${FAKE_TOKEN}`);

    await expect(notices(page)).toHaveText("Too many attempts. Try again in 1 minute.");
  });

  test("the confirmation can be reached and used from the keyboard", async ({ page, api }) => {
    await stubUnsubscribe(api);
    await page.goto(`/unsubscribe?token=${FAKE_TOKEN}`);

    await expect(page.getByText(/Reminders are off/)).toBeVisible();
    // Tab until the link is reached; it is not the first thing on the page to take focus.
    const link = page.getByRole("link", { name: "Sign in" });
    for (let i = 0; i < 20 && !(await link.evaluate((el) => el === document.activeElement)); i += 1) {
      await page.keyboard.press("Tab");
    }
    await expect(link).toBeFocused();
  });

  for (const scheme of ["light", "dark"] as const) {
    test(`the confirmation has no axe violations in ${scheme} mode`, async ({ page, api }) => {
      await setScheme(page, scheme);
      await stubUnsubscribe(api);
      await page.goto(`/unsubscribe?token=${FAKE_TOKEN}`);
      if (scheme === "dark") await expect(page.locator("html")).toHaveClass(/dark/);
      else await expect(page.locator("html")).not.toHaveClass(/dark/);

      await expect(page.getByText(/Reminders are off/)).toBeVisible();
      const results = await new AxeBuilder({ page }).withTags(["wcag2a", "wcag2aa"]).analyze();
      expect(results.violations).toEqual([]);
    });
  }

  test.describe("on a narrow screen", () => {
    test.use({ viewport: { width: 360, height: 740 } });

    test("the confirmation fits the width", async ({ page, api }) => {
      await stubUnsubscribe(api);
      await page.goto(`/unsubscribe?token=${FAKE_TOKEN}`);

      await expect(page.getByText(/Reminders are off/)).toBeVisible();
      await expect(page.getByRole("link", { name: "Sign in" })).toBeVisible();
      await expectFitsScreen(page);
    });
  });
});
