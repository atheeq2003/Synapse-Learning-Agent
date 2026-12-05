import { expect, type Page, type Route, test } from "@playwright/test";

// The API is stubbed: a toast shows when a call comes back 429 or refused for budget.

function cors(route: Route): Record<string, string> {
  return {
    "access-control-allow-origin": route.request().headers().origin ?? "*",
    "access-control-allow-credentials": "true",
    "access-control-expose-headers": "Retry-After",
  };
}

async function stubSession(page: Page) {
  await page.route("**/v1/me", (route) =>
    route.fulfill({
      headers: cors(route),
      json: { id: "u1", email: "dana@example.test", email_confirmed: true, created_at: "2026-12-01T00:00:00Z" },
    }),
  );
  await page.route("**/v1/instance", (route) =>
    route.fulfill({
      headers: cors(route),
      json: {
        mode: "self_host",
        oauth_providers: [],
        flags: {
          billing: false, budgets: false, byo_keys: false, demo: false, email: false,
          push: false, reminders: false, require_email_confirmation: false,
        },
      },
    }),
  );
}

test("a 429 shows a polite toast with the wait, and it can be dismissed", async ({ page }) => {
  await stubSession(page);
  await page.route("**/v1/status", (route) =>
    route.fulfill({
      status: 429,
      headers: { ...cors(route), "retry-after": "9", "content-type": "application/problem+json" },
      body: JSON.stringify({
        type: "about:blank", title: "Too many requests", status: 429, detail: "slow down",
        code: "rate_limited", request_id: "r1",
      }),
    }),
  );
  await page.goto("/");

  const host = page.getByLabel("Notifications");
  await expect(host).toHaveAttribute("aria-live", "polite");
  await expect(host.getByText("Too many requests. Try again in 9 s.")).toBeVisible();
  await host.getByRole("button", { name: "Dismiss" }).click();
  await expect(host.getByText("Too many requests. Try again in 9 s.")).toHaveCount(0);
});

test("a budget refusal shows its toast with the two ways out", async ({ page }) => {
  await stubSession(page);
  await page.route("**/v1/status", (route) =>
    route.fulfill({
      status: 402,
      headers: { ...cors(route), "content-type": "application/problem+json" },
      body: JSON.stringify({
        type: "about:blank", title: "Budget", status: 402, detail: "over",
        code: "budget_exceeded", request_id: "r2",
      }),
    }),
  );
  await page.goto("/");

  const host = page.getByLabel("Notifications");
  await expect(host.getByText("This month's budget would be exceeded.")).toBeVisible();
  await expect(host.getByText("Add your own key · Self-host")).toBeVisible();
});
