import type { Page, Route } from "@playwright/test";

import { PHONE, axeViolations, sidewaysScroll, smallTargets, useScheme } from "./a11y";
import { DEFAULT_THREAD, type Handler, INSTANCE, cors, expect, test } from "./fixtures";

// The surfaces a learner reaches from a map (the tutor and the "I know this" check) and the Settings
// page. Each failure the API can return (500, 429 and 404) is said in plain words, leaves the page
// usable and records nothing. The API is stubbed (fixtures.ts), so none of this needs a model.

const TOPIC = "11111111-1111-4111-8111-111111111111";
const STREAM = `**/v1/topics/${TOPIC}/map/stream`;
const LOOPS = "33333333-3333-4333-8333-333333333333";
const THREAD = DEFAULT_THREAD.id;
const LEARNER = "99999999-9999-4999-8999-999999999999";
const REPLY = "88888888-8888-4888-8888-888888888889";
const VERIFICATION = "44444444-4444-4444-8444-444444444444";

const OPEN_FAILED = "The tutor could not open this concept. Close the panel and try again.";
const COMPOSER = "Message the tutor";

type Failure = { status: number; code: string; retryAfter?: number; text: RegExp };

// A 404 reads as the generic failure, the same as a 500; a 429 says how long to wait.
const SERVER_ERROR: Failure = { status: 500, code: "internal_error", text: /Something went wrong\. Try again\./ };
const FAILURES: Failure[] = [
  SERVER_ERROR,
  { status: 429, code: "rate_limited", retryAfter: 7, text: /Too many attempts\. Try again in/ },
  { status: 404, code: "not_found", text: /Something went wrong\. Try again\./ },
];

/** An error answer in the API's problem shape, with Retry-After on a 429. */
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

const frame = (event: object) => `event: ${(event as { type: string }).type}\ndata: ${JSON.stringify({ v: 1, ...event })}\n\n`;

const MAP_FRAMES = [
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

function mapStream(route: Route) {
  const lines = ["retry: 100", ""];
  for (const { id, event } of MAP_FRAMES) {
    lines.push(`id: ${id}`, `event: ${event.type}`, `data: ${JSON.stringify({ v: 1, ...event })}`, "");
  }
  return route.fulfill({
    status: 200,
    contentType: "text/event-stream",
    headers: cors(route, { "cache-control": "no-cache" }),
    body: `${lines.join("\n")}\n`,
  });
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

const QUESTION = {
  id: "q1",
  level: "recall",
  kind: "mcq",
  stem: "What does a for loop do?",
  options: ["Repeats a block", "Defines a class", "Imports a module"],
  answered: false,
};
const VERIFICATION_BODY = {
  id: VERIFICATION,
  concept_id: LOOPS,
  status: "verifying",
  chip: "Verifying",
  questions: [QUESTION],
};

/** The Appearance section of Settings, where the theme menu sits next to the one in the app rail. */
const appearance = (page: Page) => page.locator('section[aria-labelledby="appearance-heading"]');

async function openMap(page: Page) {
  await page.route(STREAM, mapStream);
  await page.goto(`/topics/${TOPIC}`);
  await expect(page.getByTestId("map-live")).toHaveText("Map ready.");
}

async function openTutor(page: Page) {
  await openMap(page);
  await page.getByTestId("path-chip").click();
  await expect(page.getByTestId("tutor-panel")).toBeVisible();
}

/** Selects Loops on the canvas with the keyboard and opens its concept panel. */
async function selectLoops(page: Page) {
  await page.locator(".react-flow__node-concept").first().focus();
  await page.keyboard.press("Enter");
  await expect(page.getByTestId("concept-panel")).toBeVisible();
}

/** Selects Loops, then starts the check with K. */
async function openCheck(page: Page) {
  await openMap(page);
  await selectLoops(page);
  await page.keyboard.press("k");
  await expect(page.getByTestId("check-card")).toBeVisible();
}

// The tutor

for (const failure of FAILURES) {
  test(`a ${failure.status} opening the tutor says it could not open and the composer stays off`, async ({
    page,
    api,
  }) => {
    await api.route("/concepts/*/thread", unlessPreflight((route) => problem(route, failure)));
    await openMap(page);
    await page.getByTestId("path-chip").click();

    const panel = page.getByTestId("tutor-panel");
    await expect(panel.getByRole("alert")).toHaveText(OPEN_FAILED);
    await expect(panel.getByLabel(COMPOSER)).toBeDisabled();
  });

  test(`a ${failure.status} sending a message says why, keeps the thread and the next send works`, async ({
    page,
    api,
  }) => {
    let sends = 0;
    await api.json(`/threads/${THREAD}`, DEFAULT_THREAD);
    await api.route(
      "/threads/*/messages",
      unlessPreflight((route) => {
        sends += 1;
        return sends === 1 ? problem(route, failure) : replyStream(route);
      }),
    );
    await openTutor(page);

    const panel = page.getByTestId("tutor-panel");
    await expect(panel.getByText("Hello", { exact: true })).toBeVisible();
    await panel.getByLabel(COMPOSER).fill("Explain loops again");
    await page.keyboard.press("Enter");

    await expect(panel.getByRole("alert")).toHaveText(failure.text);
    await expect(panel.getByText("Hello", { exact: true })).toBeVisible();
    await expect(panel.getByLabel(COMPOSER)).toBeEnabled();

    await panel.getByLabel(COMPOSER).fill("Explain loops again");
    await page.keyboard.press("Enter");
    await expect(panel.getByTestId("tutor-messages").getByText("Loops repeat a block.")).toBeVisible();
    expect(sends).toBe(2);
  });
}

for (const scheme of ["light", "dark"] as const) {
  test(`the tutor that could not open has no axe violations in ${scheme} mode`, async ({ page, api }) => {
    await useScheme(page, scheme);
    await api.route("/concepts/*/thread", unlessPreflight((route) => problem(route, SERVER_ERROR)));
    await openMap(page);
    await page.getByTestId("path-chip").click();
    await expect(page.getByTestId("tutor-panel").getByRole("alert")).toHaveText(OPEN_FAILED);
    expect(await axeViolations(page, '[data-testid="tutor-panel"]')).toEqual([]);
  });
}

test("the tutor panel has no axe violations in dark mode", async ({ page }) => {
  await useScheme(page, "dark");
  await openTutor(page);
  expect(await axeViolations(page, '[data-testid="tutor-panel"]')).toEqual([]);
});

// The "I know this" check

for (const failure of FAILURES) {
  test(`a ${failure.status} on "I know this" says so and opens no check`, async ({ page, api }) => {
    await api.route(`/concepts/${LOOPS}/know`, unlessPreflight((route) => problem(route, failure)));
    await openMap(page);
    await selectLoops(page);
    await page.keyboard.press("k");

    await expect(page.getByTestId("concept-panel").getByRole("alert")).toHaveText(failure.text);
    await expect(page.getByTestId("check-card")).toHaveCount(0);
  });

  test(`a ${failure.status} on an answer keeps the question open, and the answer can be sent again`, async ({
    page,
    api,
  }) => {
    let answers = 0;
    await api.json(`/concepts/${LOOPS}/know`, VERIFICATION_BODY);
    await api.route(
      "/questions/q1/answers",
      unlessPreflight((route) => {
        answers += 1;
        if (answers === 1) return problem(route, failure);
        return route.fulfill({
          json: { answer_id: "a1", status: "graded", passed: true },
          headers: cors(route),
        });
      }),
    );
    await openCheck(page);

    await page.keyboard.press("1");
    await page.keyboard.press("s");
    await page.keyboard.press("Enter");
    await expect(page.getByTestId("check-result")).toHaveText(failure.text);
    await expect(page.getByTestId("check-card")).toBeVisible();
    await expect(page.getByTestId("level-tag")).toHaveText("Recall");

    await page.getByTestId("check-submit").click();
    await expect(page.getByTestId("check-result")).toHaveText("Correct.");
    expect(answers).toBe(2);
  });
}

for (const scheme of ["light", "dark"] as const) {
  test(`the check with a failed answer has no axe violations in ${scheme} mode`, async ({ page, api }) => {
    await useScheme(page, scheme);
    await api.json(`/concepts/${LOOPS}/know`, VERIFICATION_BODY);
    await api.route("/questions/q1/answers", unlessPreflight((route) => problem(route, SERVER_ERROR)));
    await openCheck(page);
    await page.keyboard.press("1");
    await page.keyboard.press("s");
    await page.keyboard.press("Enter");
    await expect(page.getByTestId("check-result")).toHaveText(SERVER_ERROR.text);
    expect(await axeViolations(page, '[data-testid="check-card"]')).toEqual([]);
  });
}

test("on a phone the check starts from the list, fits the width and meets the touch targets", async ({
  page,
  api,
}) => {
  await api.json(`/concepts/${LOOPS}/know`, VERIFICATION_BODY);
  await page.setViewportSize(PHONE);
  await openMap(page);
  await page.getByRole("button", { name: "I know this: Loops" }).click();
  await expect(page.getByTestId("check-card")).toBeVisible();

  expect(await sidewaysScroll(page)).toBe(0);
  expect(await smallTargets(page)).toEqual([]);
  expect(await axeViolations(page, '[data-testid="check-card"]')).toEqual([]);
});

// Settings

test("Settings lists the pages a learner can reach, with the theme choice", async ({ page }) => {
  await page.goto("/settings");
  await expect(page.getByRole("heading", { name: "Settings", exact: true })).toBeVisible();
  for (const name of ["Sessions", "Access log", "Delete account"]) {
    await expect(page.getByRole("link", { name, exact: true })).toBeVisible();
  }
  // With reminders and learner keys off, and no budgets, their links and the usage section are absent.
  await expect(page.getByRole("link", { name: "Reminders", exact: true })).toHaveCount(0);
  await expect(page.getByRole("link", { name: "LLM key", exact: true })).toHaveCount(0);
  await expect(page.getByRole("heading", { name: "Usage", exact: true })).toHaveCount(0);
  await expect(appearance(page).getByRole("button", { name: "Theme: System" })).toBeVisible();
});

test("with budgets on, the usage section shows the month's spend", async ({ page, api }) => {
  await api.json("/instance", { ...INSTANCE, flags: { ...INSTANCE.flags, budgets: true } });
  await page.goto("/settings");
  const usage = page.locator('section[aria-labelledby="usage-heading"]');
  await expect(usage.getByRole("heading", { name: "Usage", exact: true })).toBeVisible();
  await expect(usage).toContainText("$0.00 of $0.50 used");
});

for (const failure of FAILURES) {
  test(`a ${failure.status} reading usage hides the usage section and leaves the list usable`, async ({
    page,
    api,
  }) => {
    await api.json("/instance", { ...INSTANCE, flags: { ...INSTANCE.flags, budgets: true } });
    await api.route("/usage", unlessPreflight((route) => problem(route, failure)));
    await page.goto("/settings");
    await expect(page.getByRole("link", { name: "Sessions", exact: true })).toBeVisible();
    await expect(page.getByRole("heading", { name: "Usage", exact: true })).toHaveCount(0);
    await expect(appearance(page).getByRole("button", { name: "Theme: System" })).toBeVisible();
  });
}

test("the theme menu and the settings links work from the keyboard, and the theme is kept", async ({ page }) => {
  await page.goto("/settings");
  await appearance(page).getByRole("button", { name: "Theme: System" }).focus();
  await page.keyboard.press("Enter");
  await page.getByRole("menuitemradio", { name: "Dark" }).focus();
  await page.keyboard.press("Enter");

  await expect(page.locator("html")).toHaveClass(/dark/);
  await expect(appearance(page).getByRole("button", { name: "Theme: Dark" })).toBeVisible();
  expect(await page.evaluate(() => window.localStorage.getItem("synapse-theme"))).toBe("dark");

  await page.getByRole("link", { name: "Sessions", exact: true }).focus();
  await page.keyboard.press("Enter");
  await expect(page).toHaveURL(/\/settings\/sessions$/);
});

for (const scheme of ["light", "dark"] as const) {
  test(`Settings with the usage section has no axe violations in ${scheme} mode`, async ({ page, api }) => {
    await useScheme(page, scheme);
    await api.json("/instance", { ...INSTANCE, flags: { ...INSTANCE.flags, budgets: true } });
    await page.goto("/settings");
    await expect(page.getByRole("heading", { name: "Usage", exact: true })).toBeVisible();
    expect(await axeViolations(page)).toEqual([]);
  });
}
