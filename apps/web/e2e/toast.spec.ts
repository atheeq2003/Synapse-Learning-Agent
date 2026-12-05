import { cors, expect, test } from "./fixtures";

// The API is stubbed (see fixtures.ts): a toast shows when a call comes back 429 or refused for
// budget, from the one shared error path.

test("a 429 shows a polite toast with the wait, and it can be dismissed", async ({ page, api }) => {
  await api.route("/status", (route) =>
    route.fulfill({
      status: 429,
      headers: cors(route, { "retry-after": "9" }),
      contentType: "application/problem+json",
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

test("a budget refusal shows its toast with the two ways out", async ({ page, api }) => {
  await api.json(
    "/status",
    { type: "about:blank", title: "Budget", status: 402, detail: "over", code: "budget_exceeded", request_id: "r2" },
    402,
  );
  await page.goto("/");

  const host = page.getByLabel("Notifications");
  await expect(host.getByText("This month's budget would be exceeded.")).toBeVisible();
  await expect(host.getByText("Add your own key · Self-host")).toBeVisible();
});

test("a request nobody stubbed fails the test", async ({ page, api }) => {
  test.fail(); // the fixture's check fails this test on purpose: that is what is under test
  await page.goto("/");
  await page.evaluate(() => fetch("http://localhost:8000/v1/not-stubbed").catch(() => null));
  expect(api.unstubbed).toEqual([]);
});
