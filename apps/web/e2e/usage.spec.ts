import { expect, type Page, test } from "@playwright/test";

const PASSWORD = "correct horse battery staple";

async function signedIn(page: Page) {
  const email = `e2e-${Date.now()}-${Math.floor(Math.random() * 1e6)}@example.test`;
  await page.goto("/sign-up");
  await page.getByLabel("Email").fill(email);
  await page.getByLabel("Password").fill(PASSWORD);
  await page.getByRole("button", { name: "Create account" }).click();
  await expect(page.getByRole("status")).toHaveText(
    "Account created. Sign in.",
  );
  await page.goto("/sign-in");
  await page.getByLabel("Email").fill(email);
  await page.getByLabel("Password").fill(PASSWORD);
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByRole("heading", { name: /^(Dashboard|What do you want to learn\?)$/ })).toBeVisible();
}

/** Answer /v1/instance as the real API does, but with the budgets flag set as the test needs. */
async function budgetsFlag(page: Page, on: boolean) {
  await page.route("**/v1/instance", async (route) => {
    const response = await route.fetch();
    const body = await response.json();
    await route.fulfill({
      response,
      json: { ...body, flags: { ...body.flags, budgets: on } },
    });
  });
}

test("settings shows the monthly usage line when the instance runs budgets", async ({
  page,
}) => {
  await signedIn(page);
  await budgetsFlag(page, true);
  await page.route("**/v1/usage", (route) =>
    route.fulfill({
      json: {
        used_micro_usd: 301_000,
        limit_micro_usd: 500_000,
        resets_on: "2027-01-01",
      },
    }),
  );

  await page.goto("/settings");
  await expect(page.getByRole("heading", { name: "Usage" })).toBeVisible();
  // Spend rounds up to the cent, the limit to the nearest cent.
  await expect(
    page.getByText("$0.31 of $0.50 used · resets 1 Jan"),
  ).toBeVisible();
});

test("settings hides usage when the instance runs no budgets", async ({
  page,
}) => {
  await signedIn(page);
  await budgetsFlag(page, false);
  let asked = false;
  await page.route("**/v1/usage", async (route) => {
    asked = true;
    await route.fallback();
  });

  await page.goto("/settings");
  await expect(page.getByRole("link", { name: "Sessions" })).toBeVisible();
  await expect(page.getByRole("heading", { name: "Usage" })).toHaveCount(0);
  expect(asked).toBe(false);
});

test("settings still works when the usage request fails", async ({ page }) => {
  await signedIn(page);
  await budgetsFlag(page, true);
  await page.route("**/v1/usage", (route) => route.abort("connectionrefused"));

  await page.goto("/settings");
  await expect(page.getByRole("link", { name: "Sessions" })).toBeVisible();
  await expect(page.getByRole("heading", { name: "Usage" })).toHaveCount(0);
});
