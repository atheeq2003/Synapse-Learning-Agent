import { expect, type Page, test } from "@playwright/test";

const PASSWORD = "correct horse battery staple";
const BREAKER_TEXT =
  "Synapse has reached its spending limit for today. Maps you already have still work. New ones are back at 00:00 UTC.";
const BUDGET_TEXT =
  "You have used this month's budget. Your maps and threads still work. Add your own key or self-host to keep going.";

async function signedIn(page: Page) {
  const email = `e2e-${Date.now()}-${Math.floor(Math.random() * 1e6)}@example.test`;
  await page.goto("/sign-up");
  await page.getByLabel("Email").fill(email);
  await page.getByLabel("Password").fill(PASSWORD);
  await page.getByRole("button", { name: "Create account" }).click();
  await expect(page.getByRole("status")).toHaveText("Account created. Sign in.");
  await page.goto("/sign-in");
  await page.getByLabel("Email").fill(email);
  await page.getByLabel("Password").fill(PASSWORD);
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByRole("heading", { name: /^(Dashboard|What do you want to learn\?)$/ })).toBeVisible();
}

async function instanceBudgets(page: Page, on: boolean) {
  await page.route("**/v1/instance", async (route) => {
    const response = await route.fetch();
    const body = await response.json();
    await route.fulfill({ response, json: { ...body, flags: { ...body.flags, budgets: on } } });
  });
}

async function status(page: Page, breakerOpen: boolean) {
  await page.route("**/v1/status", (route) =>
    route.fulfill({ json: { breaker_open: breakerOpen, resets_at: "2027-01-02T00:00:00Z" } }),
  );
}

async function usageSpent(page: Page) {
  await page.route("**/v1/usage", (route) =>
    route.fulfill({
      json: { used_micro_usd: 500_000, limit_micro_usd: 500_000, resets_on: "2027-01-01" },
    }),
  );
}

test("an open circuit breaker shows a banner with the reset time and no dismiss button", async ({
  page,
}) => {
  await signedIn(page);
  await instanceBudgets(page, false);
  await status(page, true);

  await page.goto("/settings");
  await expect(page.getByRole("status").filter({ hasText: BREAKER_TEXT })).toBeVisible();
  await expect(page.getByRole("button", { name: "Dismiss" })).toHaveCount(0);
});

test("a spent monthly budget shows a banner that can be dismissed", async ({ page }) => {
  await signedIn(page);
  await instanceBudgets(page, true);
  await status(page, false);
  await usageSpent(page);

  await page.goto("/settings");
  await expect(page.getByText(BUDGET_TEXT)).toBeVisible();
  await page.getByRole("button", { name: "Dismiss" }).click();
  await expect(page.getByText(BUDGET_TEXT)).toHaveCount(0);
});

test("the breaker banner wins over the budget banner", async ({ page }) => {
  await signedIn(page);
  await instanceBudgets(page, true);
  await status(page, true);
  await usageSpent(page);

  await page.goto("/settings");
  await expect(page.getByText(BREAKER_TEXT)).toBeVisible();
  await expect(page.getByText(BUDGET_TEXT)).toHaveCount(0);
});

test("no banner shows when the status request fails", async ({ page }) => {
  await signedIn(page);
  await instanceBudgets(page, false);
  await page.route("**/v1/status", (route) => route.abort("connectionrefused"));

  await page.goto("/settings");
  await expect(page.getByRole("link", { name: "Sessions" })).toBeVisible();
  await expect(page.getByText("spending limit for today")).toHaveCount(0);
});
