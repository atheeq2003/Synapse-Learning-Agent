import type { Locator, Page, Route } from "@playwright/test";

import { PHONE, axeViolations, sidewaysScroll, smallTargets, useScheme } from "./a11y";
import { DEFAULT_THREAD, type Api, type Handler, cors, expect, INSTANCE, test } from "./fixtures";

// Reduced mode: past the plan's soft cap the tutor header says so, with the day it lasts until. The
// API is stubbed, so the spec tests the page's reading of `reduced`, not the budget itself.

const TOPIC = "11111111-1111-4111-8111-111111111111";
const LOOPS = "33333333-3333-4333-8333-333333333333";
const THREAD = DEFAULT_THREAD.id;
const LEARNER = "99999999-9999-4999-8999-999999999999";
const REPLY = "88888888-8888-4888-8888-888888888889";
const BANNER = "Reduced mode: answers use a smaller model.";
const NOTE = "Shorter answers on a smaller model until 1 Jan.";
const COMPOSER = "Message the tutor";

const frames = [
  { id: "1-0", event: { type: "map.node", ref: "root", name: "Python", description: "About it", depth: 0 } },
  { id: "2-0", event: { type: "map.node", ref: "loops", name: "Loops", description: "About loops", depth: 1 } },
  { id: "3-0", event: { type: "map.edge", src: "loops", dst: "root", edge_type: "prerequisite_of" } },
  {
    id: "4-0",
    event: {
      type: "map.states",
      nodes: [
        { ref: "root", concept_id: "55555555-5555-4555-8555-555555555555", state: "unknown", visible: true, revealable: false },
        { ref: "loops", concept_id: LOOPS, state: "unknown", visible: true, revealable: false },
      ],
      known_hidden: 0,
    },
  },
  { id: "5-0", event: { type: "map.path", order: ["loops"] } },
  { id: "6-0", event: { type: "map.done", base_map_id: "22222222-2222-4222-8222-222222222222", nodes: 2, edges: 1, dropped_edges: [] } },
];

const STREAM_BODY = [
  "retry: 100",
  "",
  ...frames.flatMap(({ id, event }) => [`id: ${id}`, `event: ${event.type}`, `data: ${JSON.stringify({ v: 1, ...event })}`, ""]),
  "",
].join("\n");

const frame = (event: { type: string } & Record<string, unknown>) =>
  `event: ${event.type}\ndata: ${JSON.stringify({ v: 1, ...event })}\n\n`;

type Failure = { status: number; code: string; retryAfter?: number };
// A 404 reads as the same failure as a 500 here; a 429 carries Retry-After and so a toast with the wait.
const FAILURES: Failure[] = [
  { status: 500, code: "internal_error" },
  { status: 429, code: "rate_limited", retryAfter: 7 },
  { status: 404, code: "not_found" },
];

/** An error answer in the API's problem shape. */
function problem(route: Route, failure: Failure) {
  return route.fulfill({
    status: failure.status,
    contentType: "application/problem+json",
    headers: cors(route, failure.retryAfter === undefined ? {} : { "retry-after": String(failure.retryAfter) }),
    body: JSON.stringify({ code: failure.code, title: "Failed", status: failure.status }),
  });
}

/** Answers the browser's preflight before a cross-origin POST, and hands every other request on. */
function unlessPreflight(handler: Handler): Handler {
  return (route) =>
    route.request().method() === "OPTIONS" ? route.fulfill({ status: 204, headers: cors(route) }) : handler(route);
}

/** A tutor reply that streams one short sentence. */
function replyStream(route: Route) {
  const body = [
    frame({ type: "msg.start", thread_id: THREAD, learner_message_id: LEARNER, message_id: REPLY }),
    frame({ type: "msg.delta", message_id: REPLY, text: "Loops repeat a block." }),
    frame({ type: "msg.done", message_id: REPLY }),
  ].join("");
  return route.fulfill({
    status: 200,
    contentType: "text/event-stream",
    headers: cors(route, { "cache-control": "no-cache" }),
    body,
  });
}

async function budgets(api: Api, usage: { reduced: boolean }) {
  await api.json("/instance", { ...INSTANCE, flags: { ...INSTANCE.flags, budgets: true } });
  await api.json("/usage", { used_micro_usd: 300_000, limit_micro_usd: 500_000, resets_on: "2027-01-01", ...usage });
}

async function openMap(page: Page, api: Api) {
  await api.route("/topics/*/map/stream", (route) =>
    route.fulfill({
      status: 200,
      contentType: "text/event-stream",
      headers: cors(route, { "cache-control": "no-cache" }),
      body: STREAM_BODY,
    }),
  );
  await page.goto(`/topics/${TOPIC}`);
  await expect(page.getByTestId("map-live")).toHaveText("Map ready.");
}

async function openTutor(page: Page, api: Api) {
  await openMap(page, api);
  await page.getByTestId("path-chip").click();
  await expect(page.getByTestId("tutor-panel")).toBeVisible();
}

/** Presses Tab until `target` has keyboard focus, so the test reaches a control the way a keyboard user does. */
async function tabUntilFocused(page: Page, target: Locator, limit = 40) {
  for (let presses = 0; presses < limit; presses += 1) {
    if (await target.evaluate((el) => el === document.activeElement)) return;
    await page.keyboard.press("Tab");
  }
  await expect(target).toBeFocused();
}

// Happy path and the empty states

test("past the soft cap the tutor header says Reduced mode and the day it lasts until", async ({ page, api }) => {
  await budgets(api, { reduced: true });
  await openTutor(page, api);

  const badge = page.getByTestId("reduced-mode");
  await expect(badge).toContainText("Reduced mode");
  await expect(badge).toContainText(NOTE);
});

test("under the soft cap the tutor header shows no reduced-mode note", async ({ page, api }) => {
  await budgets(api, { reduced: false });
  const usage = page.waitForResponse((response) => response.url().endsWith("/v1/usage"));
  await openTutor(page, api);
  await usage;

  await expect(page.getByTestId("tutor-panel")).toBeVisible();
  await expect(page.getByTestId("reduced-mode")).toHaveCount(0);
});

test("a learner whose budget is not on this instance sees no reduced-mode note", async ({ page, api }) => {
  // Self-host: no budgets, so the usage answer is never read.
  await api.json("/usage", { used_micro_usd: 0, limit_micro_usd: null, resets_on: "2027-01-01", reduced: false });
  await openTutor(page, api);

  await expect(page.getByTestId("tutor-panel")).toBeVisible();
  await expect(page.getByTestId("reduced-mode")).toHaveCount(0);
});

test("the settings page shows the reduced-mode banner, which can be dismissed", async ({ page, api }) => {
  await budgets(api, { reduced: true });
  await page.goto("/settings");

  const banner = page.getByRole("status").filter({ hasText: BANNER });
  await expect(banner).toBeVisible();
  await banner.getByRole("button", { name: "Dismiss" }).click();
  await expect(page.getByRole("status").filter({ hasText: BANNER })).toHaveCount(0);
});

test("under the soft cap the settings page shows no reduced-mode banner", async ({ page, api }) => {
  await budgets(api, { reduced: false });
  const usage = page.waitForResponse((response) => response.url().endsWith("/v1/usage"));
  await page.goto("/settings");
  await usage;

  await expect(page.getByRole("heading", { level: 1 })).toBeVisible();
  await expect(page.getByRole("status").filter({ hasText: BANNER })).toHaveCount(0);
});

test("a reply that passes the soft cap brings the reduced-mode note into the open tutor", async ({ page, api }) => {
  // The usage answer flips on the reply, as it does when the spend of that reply passes the cap.
  let reduced = false;
  await api.route(
    "/usage",
    unlessPreflight((route) =>
      route.fulfill({
        json: { used_micro_usd: 300_000, limit_micro_usd: 500_000, resets_on: "2027-01-01", reduced },
        headers: cors(route),
      }),
    ),
  );
  await api.json("/instance", { ...INSTANCE, flags: { ...INSTANCE.flags, budgets: true } });
  await api.json(`/threads/${THREAD}`, DEFAULT_THREAD);
  await api.route(
    "/threads/*/messages",
    unlessPreflight((route) => {
      reduced = true;
      return replyStream(route);
    }),
  );
  await openTutor(page, api);

  const panel = page.getByTestId("tutor-panel");
  await expect(page.getByTestId("reduced-mode")).toHaveCount(0);
  await panel.getByLabel(COMPOSER).fill("Explain loops");
  await page.keyboard.press("Enter");
  await expect(panel.getByTestId("tutor-messages").getByText("Loops repeat a block.")).toBeVisible();

  await expect(page.getByTestId("reduced-mode")).toContainText(NOTE);
});

// Failures: a failed usage read shows no note and never blocks the tutor

for (const failure of FAILURES) {
  test(`a ${failure.status} reading usage shows no reduced-mode note and the tutor still works`, async ({ page, api }) => {
    await budgets(api, { reduced: true });
    await api.route("/usage", unlessPreflight((route) => problem(route, failure)));
    await openTutor(page, api);

    const panel = page.getByTestId("tutor-panel");
    await expect(panel.getByText("Hello", { exact: true })).toBeVisible();
    await expect(panel.getByLabel(COMPOSER)).toBeEnabled();
    await expect(page.getByTestId("reduced-mode")).toHaveCount(0);
  });

  test(`a ${failure.status} reading usage shows no reduced-mode banner on Settings`, async ({ page, api }) => {
    await budgets(api, { reduced: true });
    await api.route("/usage", unlessPreflight((route) => problem(route, failure)));
    const usage = page.waitForResponse((response) => response.url().endsWith("/v1/usage"));
    await page.goto("/settings");
    await usage;

    await expect(page.getByRole("heading", { level: 1 })).toBeVisible();
    await expect(page.getByRole("status").filter({ hasText: BANNER })).toHaveCount(0);
  });
}

// Keyboard use

test("the tutor opens from the keyboard and the reduced-mode note sits in the panel", async ({ page, api }) => {
  await budgets(api, { reduced: true });
  await openMap(page, api);

  await page.getByTestId("path-chip").focus();
  await page.keyboard.press("Enter");

  const panel = page.getByTestId("tutor-panel");
  await expect(panel).toBeVisible();
  await expect(page.getByTestId("reduced-mode")).toContainText(NOTE);
  // Focus moves into the panel when it opens, so the next Tab stays with the tutor.
  const focusInPanel = await page.evaluate(() => document.activeElement?.closest('[data-testid="tutor-panel"]') !== null);
  expect(focusInPanel).toBe(true);
});

test("the reduced-mode banner can be dismissed from the keyboard", async ({ page, api }) => {
  await budgets(api, { reduced: true });
  await page.goto("/settings");

  const banner = page.getByRole("status").filter({ hasText: BANNER });
  await expect(banner).toBeVisible();
  await tabUntilFocused(page, banner.getByRole("button", { name: "Dismiss" }));
  await page.keyboard.press("Enter");
  await expect(page.getByRole("status").filter({ hasText: BANNER })).toHaveCount(0);
});

// Accessibility, in both colour schemes

for (const scheme of ["light", "dark"] as const) {
  test(`the tutor with the reduced-mode note has no axe violations in ${scheme} mode`, async ({ page, api }) => {
    await useScheme(page, scheme);
    await budgets(api, { reduced: true });
    await openTutor(page, api);
    await expect(page.getByTestId("reduced-mode")).toContainText(NOTE);
    expect(await axeViolations(page, '[data-testid="tutor-panel"]')).toEqual([]);
  });

  test(`Settings with the reduced-mode banner has no axe violations in ${scheme} mode`, async ({ page, api }) => {
    await useScheme(page, scheme);
    await budgets(api, { reduced: true });
    await page.goto("/settings");
    await expect(page.getByRole("status").filter({ hasText: BANNER })).toBeVisible();
    expect(await axeViolations(page)).toEqual([]);
  });
}

// The narrow mobile layout

test("on a phone the reduced-mode note fits inside the tutor panel", async ({ page, api }) => {
  await page.setViewportSize(PHONE);
  await budgets(api, { reduced: true });
  await openTutor(page, api);

  const badge = page.getByTestId("reduced-mode");
  await expect(badge).toContainText(NOTE);
  const box = await badge.boundingBox();
  expect(box, "the note has a box").not.toBeNull();
  expect(box!.x + box!.width).toBeLessThanOrEqual(PHONE.width);
  expect(await sidewaysScroll(page)).toBe(0);
});

test("on a phone the reduced-mode banner has no sideways scroll and its Dismiss button is a 44px target", async ({
  page,
  api,
}) => {
  await page.setViewportSize(PHONE);
  await budgets(api, { reduced: true });
  await page.goto("/settings");

  await expect(page.getByRole("status").filter({ hasText: BANNER })).toBeVisible();
  expect(await sidewaysScroll(page)).toBe(0);
  expect(await smallTargets(page)).toEqual([]);
});
