import AxeBuilder from "@axe-core/playwright";
import type { Page, Route } from "@playwright/test";

import { cors, expect, test } from "./fixtures";

// The access log under Settings, with the API stubbed. The list is newest first and pages with
// a cursor. The exports spec above covers the export events; the rest here cover the list: the
// empty state, paging, unknown events, refusals, the keyboard, both colour schemes and a narrow
// screen. The API's own writes are checked by the integration tests against Postgres.
// (The first test in this file covers the export events.)

const EXPORT_ID = "dddddddd-dddd-4ddd-8ddd-dddddddddddd";
const CREATED = "2026-12-09T10:00:00Z";
const EXPIRES = "2026-12-10T10:01:00Z";

/** The page's own alerts; Next.js adds an empty route announcer that also has the alert role. */
const alert = (page: Page) => page.getByRole("alert").filter({ hasText: /\S/ });

const AUDIT = /\/v1\/audit\/events(\?.*)?$/;

type Entry = { id: string; occurred_at: string; event: string; result: string };
type Answer = { items: Entry[]; next_cursor: string | null };

function entry(n: number, event: string, result = "success"): Entry {
  return {
    id: `a0000000-0000-4000-8000-${String(n).padStart(12, "0")}`,
    occurred_at: CREATED,
    event,
    result,
  };
}

/** Answers `GET /v1/audit/events` for each cursor ("" for the first page). Any other cursor falls
 * through to the shared fixture, which fails the test as an unstubbed call. */
async function stubLog(page: Page, byCursor: Record<string, Answer>) {
  await page.route(AUDIT, (route: Route) => {
    if (route.request().method() !== "GET") return route.fallback();
    const cursor = new URL(route.request().url()).searchParams.get("cursor") ?? "";
    const answer = byCursor[cursor];
    if (!answer) return route.fallback();
    return route.fulfill({ json: answer, headers: cors(route) });
  });
}

/** Moves focus with Tab from the top of the page until the element is focused. */
async function tabTo(page: Page, name: string) {
  const target = page.getByRole("button", { name });
  for (let i = 0; i < 80; i += 1) {
    await page.keyboard.press("Tab");
    if (await target.evaluate((el) => el === document.activeElement)) break;
  }
  await expect(target).toBeFocused();
}

/** The Event column in display order, without the header row. */
async function eventColumn(page: Page): Promise<string[]> {
  const rows = page.getByRole("table").getByRole("row");
  const count = await rows.count();
  const events: string[] = [];
  for (let i = 1; i < count; i += 1) {
    events.push((await rows.nth(i).getByRole("cell").nth(1).textContent()) ?? "");
  }
  return events;
}

test("the access log opens from Settings and lists events newest first", async ({ page }) => {
  await stubLog(page, {
    "": {
      items: [
        entry(1, "memory_reset"),
        entry(2, "password_changed"),
        entry(3, "sign_in"),
      ],
      next_cursor: null,
    },
  });

  await page.goto("/settings");
  await page.getByRole("link", { name: "Access log" }).click();
  await expect(page).toHaveURL(/\/settings\/access-log$/);
  await expect(page.getByRole("heading", { name: "Access log" })).toBeVisible();
  await expect(page.getByRole("row")).toHaveCount(4); // the header and the three events

  expect(await eventColumn(page)).toEqual(["Memory reset", "Password changed", "Sign-in"]);
  await expect(page.getByRole("columnheader", { name: "Time" })).toBeVisible();
  await expect(page.getByRole("columnheader", { name: "Event" })).toBeVisible();
  await expect(page.getByRole("columnheader", { name: "Result" })).toBeVisible();
});

test("Load more appends the next page without repeating a row", async ({ page }) => {
  const cursors: string[] = [];
  await page.route(AUDIT, (route: Route) => {
    if (route.request().method() !== "GET") return route.fallback();
    const cursor = new URL(route.request().url()).searchParams.get("cursor") ?? "";
    cursors.push(cursor);
    const pages: Record<string, Answer> = {
      "": { items: [entry(1, "sign_in"), entry(2, "session_created")], next_cursor: "c1" },
      c1: {
        items: [entry(3, "password_changed"), entry(4, "email_changed")],
        next_cursor: "c2",
      },
      c2: { items: [entry(5, "memory_reset")], next_cursor: null },
    };
    const answer = pages[cursor];
    if (!answer) return route.fallback();
    return route.fulfill({ json: answer, headers: cors(route) });
  });

  await page.goto("/settings/access-log");
  await expect(page.getByRole("row")).toHaveCount(3);

  await page.getByRole("button", { name: "Load more" }).click();
  await expect(page.getByRole("row")).toHaveCount(5);
  await page.getByRole("button", { name: "Load more" }).click();
  await expect(page.getByRole("row")).toHaveCount(6);

  expect(await eventColumn(page)).toEqual([
    "Sign-in",
    "New session started",
    "Password changed",
    "Email changed",
    "Memory reset",
  ]);
  expect(cursors).toEqual(["", "c1", "c2"]);
  await expect(page.getByRole("button", { name: "Load more" })).toHaveCount(0);
});

test("a new account sees the empty state and no table", async ({ page }) => {
  await stubLog(page, { "": { items: [], next_cursor: null } });

  await page.goto("/settings/access-log");
  await expect(page.getByText("No security events yet.")).toBeVisible();
  await expect(page.getByRole("table")).toHaveCount(0);
  await expect(page.getByRole("button", { name: "Load more" })).toHaveCount(0);
});

test("an export shows Export requested and Export downloaded on the access log", async ({
  page,
  api,
}) => {
  // Events the API would have recorded, newest first.
  const recorded: string[] = [];

  await api.route("/exports", (route: Route) => {
    if (route.request().method() !== "POST") return route.fallback();
    recorded.unshift("export_requested");
    return route.fulfill({
      status: 202,
      json: { id: EXPORT_ID, status: "queued", created_at: CREATED },
      headers: cors(route),
    });
  });

  let polls = 0;
  await api.route(`/exports/${EXPORT_ID}`, (route: Route) => {
    polls += 1;
    return route.fulfill({
      json:
        polls > 1
          ? {
              id: EXPORT_ID,
              status: "ready",
              created_at: CREATED,
              ready_at: "2026-12-09T10:01:00Z",
              expires_at: EXPIRES,
            }
          : { id: EXPORT_ID, status: "queued", created_at: CREATED },
      headers: cors(route),
    });
  });

  await api.route(`/exports/${EXPORT_ID}/download`, (route: Route) => {
    if (route.request().method() !== "GET") return route.fallback();
    recorded.unshift("export_downloaded");
    return route.fulfill({ status: 204, headers: cors(route) });
  });

  await api.route("/audit/events", (route: Route) =>
    route.fulfill({
      json: {
        items: recorded.map((event, index) => entry(index + 1, event)),
        next_cursor: null,
      },
      headers: cors(route),
    }),
  );

  await page.goto("/memory");
  await page.getByRole("button", { name: "Export everything" }).click();
  const link = page.getByRole("link", { name: "Download your archive" });
  await expect(link).toBeVisible();
  await link.click();
  await expect.poll(() => recorded.length).toBe(2);

  await page.goto("/settings/access-log");
  await expect(page.getByRole("heading", { name: "Access log" })).toBeVisible();
  const rows = page.getByRole("row");
  await expect(rows).toHaveCount(3); // the header and the two events
  await expect(rows.nth(1)).toContainText("Export downloaded");
  await expect(rows.nth(2)).toContainText("Export requested");
  await expect(page.getByText("No security events yet.")).toHaveCount(0);
});

test("an event name the page does not know shows as Other event", async ({ page }) => {
  await stubLog(page, {
    "": { items: [entry(1, "some_new_thing", "failure")], next_cursor: null },
  });

  await page.goto("/settings/access-log");
  await expect(page.getByRole("cell", { name: "Other event" })).toBeVisible();
  await expect(page.getByText("some_new_thing")).toHaveCount(0);
  await expect(page.getByRole("cell", { name: "Failed" })).toBeVisible();
});

test("a server error on the first load says so and Try again recovers", async ({ page }) => {
  let calls = 0;
  await page.route(AUDIT, (route: Route) => {
    if (route.request().method() !== "GET") return route.fallback();
    calls += 1;
    if (calls === 1) {
      return route.fulfill({
        status: 500,
        contentType: "application/problem+json",
        json: { code: "internal_error", title: "Internal error", status: 500 },
        headers: cors(route),
      });
    }
    return route.fulfill({
      json: { items: [entry(1, "sign_in")], next_cursor: null },
      headers: cors(route),
    });
  });

  await page.goto("/settings/access-log");
  await expect(alert(page)).toHaveText("Something went wrong. Try again.");
  await expect(page.getByRole("table")).toHaveCount(0);
  await page.getByRole("button", { name: "Try again" }).click();
  await expect(page.getByRole("cell", { name: "Sign-in" })).toBeVisible();
  expect(calls).toBe(2);
});

test("a refused request (429) shows the wait and Try again recovers", async ({ page }) => {
  let calls = 0;
  await page.route(AUDIT, (route: Route) => {
    if (route.request().method() !== "GET") return route.fallback();
    calls += 1;
    if (calls === 1) {
      return route.fulfill({
        status: 429,
        contentType: "application/problem+json",
        json: { code: "rate_limited", title: "Too many requests", status: 429 },
        headers: cors(route, { "retry-after": "30" }),
      });
    }
    return route.fulfill({
      json: { items: [entry(1, "sign_in")], next_cursor: null },
      headers: cors(route),
    });
  });

  await page.goto("/settings/access-log");
  await expect(alert(page).first()).toHaveText("Too many attempts. Try again in 30 seconds.");
  await expect(page.getByRole("table")).toHaveCount(0);
  await page.getByRole("button", { name: "Try again" }).click();
  await expect(page.getByRole("cell", { name: "Sign-in" })).toBeVisible();
});

test("keyboard alone reaches Load more and Enter appends the next page", async ({ page }) => {
  await stubLog(page, {
    "": { items: [entry(1, "sign_in"), entry(2, "session_created")], next_cursor: "c1" },
    c1: { items: [entry(3, "memory_reset")], next_cursor: null },
  });

  await page.goto("/settings/access-log");
  await expect(page.getByRole("row")).toHaveCount(3);
  await tabTo(page, "Load more");
  await page.keyboard.press("Enter");
  await expect(page.getByRole("row")).toHaveCount(4);
  await expect(page.getByRole("cell", { name: "Memory reset" })).toBeVisible();
  await expect(page.getByRole("button", { name: "Load more" })).toHaveCount(0);
});

for (const scheme of ["light", "dark"] as const) {
  test(`the access log has no axe violations in ${scheme} mode`, async ({ page }) => {
    await page.addInitScript(
      (value) => window.localStorage.setItem("synapse-theme", value),
      scheme,
    );
    await stubLog(page, {
      "": { items: [entry(1, "sign_in"), entry(2, "export_downloaded")], next_cursor: "c1" },
    });

    await page.goto("/settings/access-log");
    if (scheme === "dark") await expect(page.locator("html")).toHaveClass(/dark/);
    else await expect(page.locator("html")).not.toHaveClass(/dark/);

    await expect(page.getByRole("cell", { name: "Export downloaded" })).toBeVisible();
    expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);
  });
}

test("on a narrow screen the table fits the width and Load more stays usable", async ({ page }) => {
  await page.setViewportSize({ width: 360, height: 740 });
  await stubLog(page, {
    "": {
      items: [
        entry(1, "account_deletion_requested", "failure"),
        entry(2, "byo_key_first_used"),
      ],
      next_cursor: "c1",
    },
  });

  await page.goto("/settings/access-log");
  await expect(page.getByRole("cell", { name: "Account deletion requested" })).toBeVisible();
  const noSideScroll = await page.evaluate(
    () => document.documentElement.scrollWidth <= window.innerWidth,
  );
  expect(noSideScroll).toBe(true);
  const more = page.getByRole("button", { name: "Load more" });
  const box = await more.boundingBox();
  expect(box).not.toBeNull();
  expect(box!.x + box!.width).toBeLessThanOrEqual(360);
});
