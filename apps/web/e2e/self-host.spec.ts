import { expect, test } from "./fixtures";

// A self-hosted instance with no email provider: budgets, demo, reminders, BYO keys, email and
// OAuth are all off. The stubbed API answers with those flags (fixtures.ts defaults).

test("a self-hosted instance offers no budget, reminder, key or provider controls", async ({
  page,
  api,
}) => {
  await page.goto("/settings");
  await expect(page.getByRole("link", { name: "Sessions" })).toBeVisible();
  await expect(page.getByRole("link", { name: "Access log" })).toBeVisible();
  await expect(page.getByRole("link", { name: "Reminders" })).toHaveCount(0);
  await expect(page.getByRole("link", { name: "LLM key" })).toHaveCount(0);
  await expect(page.getByRole("heading", { name: "Usage" })).toHaveCount(0);

  await page.goto("/sign-up");
  await expect(page.getByRole("heading", { name: "Create your account" })).toBeVisible();
  await expect(page.getByRole("button", { name: /GitHub|Google/ })).toHaveCount(0);

  expect(api.unstubbed).toEqual([]);
});
