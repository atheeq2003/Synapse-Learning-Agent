import AxeBuilder from "@axe-core/playwright";
import type { Locator, Page, Route } from "@playwright/test";

import { type Api, expect, INSTANCE, test } from "./fixtures";

// Settings → LLM key with the API stubbed (see fixtures.ts). The key is an obvious fake and is
// never sent anywhere real. The stub keeps the saved key in memory, so Save and Delete change
// what the page reads back, as the API would.

const FAKE_KEY = "sk-ant-FAKE-e2e-not-a-real-key-7777"; // gitleaks:allow (fake test key)
const LAST_FOUR = "7777";
const ADDED_ON = "2026-12-09";
const SAVED_TEXT = new RegExp(`ending in •••• ${LAST_FOUR}, added on ${ADDED_ON}\\.`);
const HOSTED = {
  ...INSTANCE,
  mode: "hosted",
  flags: { ...INSTANCE.flags, byo_keys: true },
};

type Saves = { bodies: unknown[]; deletes: number };

/** Hosted instance with learner keys on, and a key store that Save and Delete write to. */
async function stubKeys(
  page: Page,
  api: Api,
  options: { saved?: boolean; save?: { status: number; code: string } | null; deleteStatus?: number } = {},
): Promise<Saves> {
  const calls: Saves = { bodies: [], deletes: 0 };
  let stored = options.saved === true;
  await api.json("/instance", HOSTED);
  await api.route("/llm-keys", (route: Route) => {
    if (route.request().method() !== "GET") return route.fallback();
    return route.fulfill({
      json: stored ? [{ provider: "anthropic", last_four: LAST_FOUR, added_on: ADDED_ON }] : [],
    });
  });
  await api.route("/llm-keys/anthropic", async (route: Route) => {
    const method = route.request().method();
    if (method === "PUT") {
      calls.bodies.push(route.request().postDataJSON());
      if (options.save) {
        return route.fulfill({
          status: options.save.status,
          contentType: "application/problem+json",
          json: { type: "about:blank", title: options.save.code, status: options.save.status, code: options.save.code },
        });
      }
      stored = true;
      return route.fulfill({
        json: { provider: "anthropic", last_four: LAST_FOUR, added_on: ADDED_ON },
      });
    }
    if (method === "DELETE") {
      calls.deletes += 1;
      if (options.deleteStatus) {
        return route.fulfill({
          status: options.deleteStatus,
          contentType: "application/problem+json",
          json: { type: "about:blank", title: "Error", status: options.deleteStatus, code: "unknown" },
        });
      }
      stored = false;
      return route.fulfill({ status: 204, body: "" });
    }
    return route.fallback();
  });
  return calls;
}

/** Press Tab until `target` has focus. Fails after a bounded number of presses. */
async function tabUntil(page: Page, target: Locator, limit = 40) {
  for (let i = 0; i < limit; i += 1) {
    if (await target.evaluate((node) => node === document.activeElement)) return;
    await page.keyboard.press("Tab");
  }
  await expect(target).toBeFocused();
}

test("the LLM key link shows on a hosted instance with learner keys on", async ({ page, api }) => {
  await stubKeys(page, api);
  await page.goto("/settings");
  await page.getByRole("link", { name: "LLM key" }).click();
  await expect(page).toHaveURL(/\/settings\/llm-key$/);
  await expect(page.getByRole("heading", { name: "LLM key" })).toBeVisible();
  await expect(page.getByLabel("API key")).toBeVisible();
});

test("the LLM key section is hidden when learner keys are off", async ({ page, api }) => {
  await api.json("/instance", INSTANCE);
  await page.goto("/settings");
  await expect(page.getByRole("link", { name: "Delete account" })).toBeVisible();
  await expect(page.getByRole("link", { name: "LLM key" })).toHaveCount(0);

  await page.goto("/settings/llm-key");
  await expect(
    page.getByText("This instance does not let you add your own LLM key."),
  ).toBeVisible();
  await expect(page.getByLabel("API key")).toHaveCount(0);
  await expect(page.getByRole("button", { name: "Save key" })).toHaveCount(0);
});

test("saving shows the last four characters and the date, and clears the field", async ({ page, api }) => {
  const calls = await stubKeys(page, api);
  await page.goto("/settings/llm-key");
  await expect(page.getByText("No key saved.")).toBeVisible();

  await page.getByLabel("API key").fill(FAKE_KEY);
  await page.getByRole("button", { name: "Save key" }).click();

  await expect(page.getByText(SAVED_TEXT)).toBeVisible();
  await expect(page.getByLabel("API key")).toHaveValue("");
  await expect(page.getByRole("heading", { name: "Replace your key" })).toBeVisible();
  expect(calls.bodies).toHaveLength(1);
  expect(calls.bodies[0]).toMatchObject({ api_key: FAKE_KEY });
});

test("the key text never appears in the page after saving", async ({ page, api }) => {
  await stubKeys(page, api);
  await page.goto("/settings/llm-key");
  await page.getByLabel("API key").fill(FAKE_KEY);
  await page.getByRole("button", { name: "Save key" }).click();
  await expect(page.getByText(SAVED_TEXT)).toBeVisible();

  expect(await page.content()).not.toContain(FAKE_KEY);
  expect(await page.locator("body").innerText()).not.toContain(FAKE_KEY);
});

test("the saved key is shown from its metadata on a later visit", async ({ page, api }) => {
  await stubKeys(page, api, { saved: true });
  await page.goto("/settings/llm-key");
  await expect(page.getByText(SAVED_TEXT)).toBeVisible();
  await expect(page.getByRole("button", { name: "Delete key" })).toBeVisible();
});

test("Delete removes the key and the page confirms that none is saved", async ({ page, api }) => {
  const calls = await stubKeys(page, api, { saved: true });
  await page.goto("/settings/llm-key");
  await expect(page.getByText(SAVED_TEXT)).toBeVisible();

  await page.getByRole("button", { name: "Delete key" }).click();

  await expect(page.getByText("No key saved.")).toBeVisible();
  await expect(page.getByRole("button", { name: "Delete key" })).toHaveCount(0);
  expect(calls.deletes).toBe(1);
});

test("a failed save shows a clear message and keeps nothing", async ({ page, api }) => {
  const calls = await stubKeys(page, api, { save: { status: 500, code: "unknown" } });
  await page.goto("/settings/llm-key");
  await page.getByLabel("API key").fill(FAKE_KEY);
  await page.getByRole("button", { name: "Save key" }).click();

  await expect(page.locator("#llm-key-error")).toHaveText("Something went wrong. Try again.");
  await expect(page.getByText("No key saved.")).toBeVisible();
  await expect(page.getByLabel("API key")).toHaveValue("");
  expect(calls.bodies).toHaveLength(1);
});

test("a key with the wrong shape is refused in plain words", async ({ page, api }) => {
  await stubKeys(page, api, { save: { status: 422, code: "byo_key_format" } });
  await page.goto("/settings/llm-key");
  await page.getByLabel("API key").fill("not-a-key");
  await page.getByRole("button", { name: "Save key" }).click();
  await expect(page.locator("#llm-key-error")).toHaveText(
    "That does not look like a provider key. Check it and try again.",
  );
});

test("an invalid Anthropic key is named in the error", async ({ page, api }) => {
  await stubKeys(page, api, { save: { status: 422, code: "byo_key_invalid" } });
  await page.goto("/settings/llm-key");
  await page.getByLabel("API key").fill(FAKE_KEY);
  await page.getByRole("button", { name: "Save key" }).click();
  await expect(page.locator("#llm-key-error")).toContainText("Your Anthropic key was rejected");
});

test("a failed delete keeps the saved key on the page", async ({ page, api }) => {
  await stubKeys(page, api, { saved: true, deleteStatus: 500 });
  await page.goto("/settings/llm-key");
  await page.getByRole("button", { name: "Delete key" }).click();
  await expect(page.locator("#llm-key-error")).toHaveText("Something went wrong. Try again.");
  await expect(page.getByText(SAVED_TEXT)).toBeVisible();
});

test("the form and delete work from the keyboard", async ({ page, api }) => {
  const calls = await stubKeys(page, api);
  await page.goto("/settings/llm-key");
  await expect(page.getByText("No key saved.")).toBeVisible();

  const input = page.getByLabel("API key");
  await tabUntil(page, input);
  await page.keyboard.type(FAKE_KEY);
  await tabUntil(page, page.getByRole("button", { name: "Save key" }));
  await page.keyboard.press("Enter");

  await expect(page.getByText(SAVED_TEXT)).toBeVisible();
  await expect(input).toHaveValue("");
  expect(calls.bodies).toHaveLength(1);

  await tabUntil(page, page.getByRole("button", { name: "Delete key" }));
  await page.keyboard.press("Enter");
  await expect(page.getByText("No key saved.")).toBeVisible();
  expect(calls.deletes).toBe(1);
});

for (const scheme of ["light", "dark"] as const) {
  test(`the LLM key page has no axe violations in ${scheme} mode`, async ({ page, api }) => {
    await page.addInitScript(
      (value) => window.localStorage.setItem("synapse-theme", value),
      scheme,
    );
    await stubKeys(page, api, { saved: true });
    await page.goto("/settings/llm-key");
    await expect(page.getByText(SAVED_TEXT)).toBeVisible();
    if (scheme === "dark") {
      await expect(page.locator("html")).toHaveClass(/dark/);
    }
    const results = await new AxeBuilder({ page }).withTags(["wcag2a", "wcag2aa"]).analyze();
    expect(results.violations).toEqual([]);
  });
}

test.describe("on a narrow phone screen", () => {
  test.use({ viewport: { width: 360, height: 740 } });

  test("the form and the saved state fit the width without sideways scrolling", async ({ page, api }) => {
    await stubKeys(page, api, { saved: true });
    await page.goto("/settings/llm-key");
    await expect(page.getByText(SAVED_TEXT)).toBeVisible();

    const fits = await page.evaluate(
      () => document.documentElement.scrollWidth <= window.innerWidth,
    );
    expect(fits).toBe(true);

    const save = page.getByRole("button", { name: "Save key" });
    const remove = page.getByRole("button", { name: "Delete key" });
    for (const control of [page.getByLabel("API key"), save, remove]) {
      const box = await control.boundingBox();
      expect(box).not.toBeNull();
      expect(box!.x).toBeGreaterThanOrEqual(0);
      expect(box!.x + box!.width).toBeLessThanOrEqual(360);
    }
  });
});
