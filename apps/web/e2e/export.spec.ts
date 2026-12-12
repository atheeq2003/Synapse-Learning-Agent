import AxeBuilder from "@axe-core/playwright";
import type { Page, Route } from "@playwright/test";

import { type Api, cors, expect, test } from "./fixtures";

// "Export everything" on the Memory page, with the API stubbed: the archive is being prepared,
// then ready with a link that ends after 24 hours; or it fails and the page says so. A refused
// request, keyboard use and accessibility in both colour schemes are covered too.

const EXPORT_ID = "cccccccc-cccc-4ccc-8ccc-cccccccccccc";
const CREATED = "2026-12-08T10:00:00Z";
const EXPIRES = "2026-12-09T10:01:00Z";

/** The page's own alerts; Next.js adds an empty route announcer that also has the alert role. */
const alert = (page: Page) => page.getByRole("alert").filter({ hasText: /\S/ });

const READY = {
  id: EXPORT_ID,
  status: "ready",
  created_at: CREATED,
  ready_at: "2026-12-08T10:01:00Z",
  expires_at: EXPIRES,
};

/** A POST that starts the archive, answered as queued. */
async function stubStart(api: Api, onRequest?: () => void) {
  await api.route("/exports", (route: Route) => {
    if (route.request().method() !== "POST") return route.fallback();
    onRequest?.();
    return route.fulfill({
      status: 202,
      json: { id: EXPORT_ID, status: "queued", created_at: CREATED },
      headers: cors(route),
    });
  });
}

/** The status of the archive, answered as ready from the second poll on. */
async function stubReady(api: Api) {
  let polls = 0;
  await api.route(`/exports/${EXPORT_ID}`, (route: Route) => {
    polls += 1;
    return route.fulfill({
      json: polls > 1 ? READY : { id: EXPORT_ID, status: "queued", created_at: CREATED },
      headers: cors(route),
    });
  });
}

test("Export everything starts the request, shows the preparing text, then the link with its expiry", async ({
  page,
  api,
}) => {
  let started = 0;
  await stubStart(api, () => (started += 1));
  await stubReady(api);

  await page.goto("/memory");
  await page.getByRole("button", { name: "Export everything" }).click();
  await expect.poll(() => started).toBe(1);
  await expect(page.getByText("Preparing your archive…")).toBeVisible();

  const link = page.getByRole("link", { name: "Download your archive" });
  await expect(link).toBeVisible();
  await expect(link).toHaveAttribute(
    "href",
    new RegExp(`/v1/exports/${EXPORT_ID}/download$`),
  );
  await expect(page.getByText(/Link expires/)).toBeVisible();
  await expect(page.getByText("Preparing your archive…")).toHaveCount(0);
});

test("a failed export says it didn't finish and offers another try", async ({ page, api }) => {
  await stubStart(api);
  await api.route(`/exports/${EXPORT_ID}`, (route: Route) =>
    route.fulfill({
      json: { id: EXPORT_ID, status: "failed", created_at: CREATED },
      headers: cors(route),
    }),
  );

  await page.goto("/memory");
  await page.getByRole("button", { name: "Export everything" }).click();
  await expect(alert(page)).toHaveText("The export didn't finish. Try again.");
  await expect(page.getByRole("button", { name: "Try again" })).toBeEnabled();
  await expect(page.getByRole("link", { name: "Download your archive" })).toHaveCount(0);
});

test("a refused request (429) shows the wait and the button stays usable", async ({ page, api }) => {
  await api.route("/exports", (route: Route) =>
    route.request().method() === "POST"
      ? route.fulfill({
          status: 429,
          contentType: "application/problem+json",
          json: { code: "rate_limited", title: "Too many requests", status: 429 },
          headers: cors(route, { "retry-after": "30" }),
        })
      : route.fallback(),
  );

  await page.goto("/memory");
  await page.getByRole("button", { name: "Export everything" }).click();
  await expect(alert(page).first()).toHaveText(
    "Too many attempts. Try again in 30 seconds.",
  );
  await expect(page.getByText("Preparing your archive…")).toHaveCount(0);
  await expect(page.getByRole("button", { name: "Export everything" })).toBeEnabled();
  await expect(page.getByRole("link", { name: "Download your archive" })).toHaveCount(0);
});

test("the export is started and read with the keyboard alone", async ({ page, api }) => {
  let started = 0;
  await stubStart(api, () => (started += 1));
  await stubReady(api);

  await page.goto("/memory");
  const button = page.getByRole("button", { name: "Export everything" });
  // Tab on from the top of the page until the button has focus.
  for (let i = 0; i < 60; i += 1) {
    await page.keyboard.press("Tab");
    if (await button.evaluate((el) => el === document.activeElement)) break;
  }
  await expect(button).toBeFocused();
  await page.keyboard.press("Enter");
  await expect.poll(() => started).toBe(1);
  await expect(page.getByText("Preparing your archive…")).toBeVisible();

  const link = page.getByRole("link", { name: "Download your archive" });
  await expect(link).toBeVisible();
  // Focus can start after the link (the page's own controls come first), so Shift+Tab walks back too.
  for (const key of ["Tab", "Shift+Tab"] as const) {
    for (let i = 0; i < 60; i += 1) {
      if (await link.evaluate((el) => el === document.activeElement)) break;
      await page.keyboard.press(key);
    }
  }
  await expect(link).toBeFocused();
});

// The download is a plain link to the API's redirect, so the browser, not the panel, shows a
// refused download. The panel has no message for it yet: this test stays skipped until it does.
test.fixme("a 404 on download is shown on the page as a clear message", async ({ page, api }) => {
  await stubStart(api);
  await stubReady(api);
  await api.route(`/exports/${EXPORT_ID}/download`, (route: Route) =>
    route.fulfill({
      status: 404,
      contentType: "application/problem+json",
      json: { code: "not_found", title: "Not found", status: 404 },
      headers: cors(route),
    }),
  );

  await page.goto("/memory");
  await page.getByRole("button", { name: "Export everything" }).click();
  await page.getByRole("link", { name: "Download your archive" }).click();
  await expect(alert(page)).toBeVisible();
  await expect(page.getByRole("link", { name: "Download your archive" })).toHaveCount(0);
});

for (const scheme of ["light", "dark"] as const) {
  test(`the export panel has no axe violations in ${scheme} mode`, async ({ page, api }) => {
    await page.addInitScript(
      (value) => window.localStorage.setItem("synapse-theme", value),
      scheme,
    );
    await stubStart(api);
    await stubReady(api);

    await page.goto("/memory");
    if (scheme === "dark") await expect(page.locator("html")).toHaveClass(/dark/);
    else await expect(page.locator("html")).not.toHaveClass(/dark/);

    await page.getByRole("button", { name: "Export everything" }).click();
    await expect(page.getByRole("link", { name: "Download your archive" })).toBeVisible();
    expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);
  });
}
