import AxeBuilder from "@axe-core/playwright";
import type { Route } from "@playwright/test";

import { cors, expect, INSTANCE, test } from "./fixtures";

// Settings → Reminders and the unsubscribe link, with the API stubbed (see fixtures.ts). The stub
// keeps the saved settings in memory so a save changes what the page reads back.

const REMINDERS_ON = { ...INSTANCE, flags: { ...INSTANCE.flags, email: true, reminders: true } };
// An obvious fake, never a working signed link.
const FAKE_TOKEN = "00000000-0000-7000-8000-000000000001.0000fakefake";

test("the Reminders link shows only when the instance has reminders", async ({ page, api }) => {
  await api.json("/instance", REMINDERS_ON);
  await page.goto("/settings");
  await expect(page.getByRole("link", { name: "Reminders" })).toBeVisible();
});

test("the Reminders section is hidden when reminders are off", async ({ page, api }) => {
  await api.json("/instance", INSTANCE);
  await page.goto("/settings");
  await expect(page.getByRole("link", { name: "Delete account" })).toBeVisible();
  await expect(page.getByRole("link", { name: "Reminders" })).toHaveCount(0);

  await page.goto("/settings/reminders");
  await expect(page.getByText("Review reminders are not available on this instance.")).toBeVisible();
  await expect(page.getByRole("button", { name: "Save reminders" })).toHaveCount(0);
});

test("saving a new hour and turning reminders off is saved and read back", async ({ page, api }) => {
  await api.json("/instance", REMINDERS_ON);
  const saves: unknown[] = [];
  let stored = { enabled: true, hour: 8, timezone: "UTC" };
  await api.route("/reminders", (route: Route) => {
    const method = route.request().method();
    if (method === "PATCH") {
      saves.push(route.request().postDataJSON());
      stored = { ...stored, ...(route.request().postDataJSON() as object) };
      return route.fulfill({ json: stored });
    }
    if (method === "GET") return route.fulfill({ json: stored });
    return route.fallback();
  });

  await page.goto("/settings/reminders");
  await expect(page.getByLabel("Reminder time")).toHaveValue("8");
  await page.getByLabel("Reminder time").selectOption("18");
  await page.getByLabel("Send me a reminder when reviews are due").uncheck();
  await page.getByRole("button", { name: "Save reminders" }).click();

  await expect(page.getByText("Saved.")).toBeVisible();
  expect(saves).toHaveLength(1);
  expect(saves[0]).toMatchObject({ enabled: false, hour: 18 });
  await expect(page.getByLabel("Send me a reminder when reviews are due")).not.toBeChecked();

  const results = await new AxeBuilder({ page }).withTags(["wcag2a", "wcag2aa"]).analyze();
  expect(results.violations).toEqual([]);
});

test("the unsubscribe link turns reminders off with no sign-in", async ({ page, api }) => {
  const calls: unknown[] = [];
  await api.route("/reminders/unsubscribe", (route: Route) => {
    if (route.request().method() !== "POST") return route.fallback();
    calls.push(route.request().postDataJSON());
    return route.fulfill({ status: 204, body: "" });
  });

  await page.goto(`/unsubscribe?token=${FAKE_TOKEN}`);
  await expect(page.getByText(/Reminders are off/)).toBeVisible();
  expect(calls).toEqual([{ token: FAKE_TOKEN }]);
  await expect(page).not.toHaveURL(/token=/);
});

test("a refused unsubscribe link says so", async ({ page, api }) => {
  await api.route("/reminders/unsubscribe", (route: Route) =>
    route.fulfill({
      status: 400,
      contentType: "application/problem+json",
      json: { type: "about:blank", title: "This link is not valid.", status: 400, code: "reminder_link_invalid" },
    }),
  );
  await page.goto(`/unsubscribe?token=${FAKE_TOKEN}`);
  await expect(page.locator('[role="alert"]:not(#__next-route-announcer__)')).toBeVisible();
  await expect(page.getByText(/Reminders are off/)).toHaveCount(0);
});

test.describe("the save uses the learner's time zone", () => {
  test.use({ timezoneId: "Europe/London" });

  test("the hour is saved with the browser's zone and the page names that zone", async ({ page, api }) => {
    await api.json("/instance", REMINDERS_ON);
    const saves: Record<string, unknown>[] = [];
    let stored = { enabled: true, hour: 8, timezone: "UTC" };
    await api.route("/reminders", (route: Route) => {
      const method = route.request().method();
      if (method === "PATCH") {
        const body = route.request().postDataJSON() as Record<string, unknown>;
        saves.push(body);
        stored = { ...stored, ...body } as typeof stored;
        return route.fulfill({ json: stored, headers: cors(route) });
      }
      if (method === "GET") return route.fulfill({ json: stored, headers: cors(route) });
      return route.fallback();
    });

    await page.goto("/settings/reminders");
    await page.getByLabel("Reminder time").selectOption("7");
    await page.getByRole("button", { name: "Save reminders" }).click();

    await expect(page.getByText("Saved.")).toBeVisible();
    expect(saves[0]).toMatchObject({ enabled: true, hour: 7, timezone: "Europe/London" });
    await expect(page.getByText("Times are in Europe/London.")).toBeVisible();
  });
});
