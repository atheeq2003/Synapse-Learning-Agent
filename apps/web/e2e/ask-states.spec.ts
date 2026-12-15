import { type Locator, type Page, type Route } from "@playwright/test";

import { PHONE, axeViolations, sidewaysScroll, smallTargets, useScheme } from "./a11y";
import {
  ALLOWED,
  DAYS,
  DUE,
  GOAL,
  NO_RUNS_LEFT,
  PLAN,
  RUN,
  WITH_TOPIC,
  FAILURES,
  NOT_FOUND,
  RATE_LIMITED,
  SERVER_ERROR,
  acceptRunStart,
  askField,
  examples,
  fulfillStream,
  openDashboard,
  plan,
  problem,
  streamBody,
  unlessPreflight,
  type Failure,
} from "./ask-stubs";
import { cors, expect, test } from "./fixtures";

// The ask box, the activity panel and the plan view in the states a learner can meet: nothing typed
// yet, nothing to report, the daily limit, every failure the API can answer (500, 429 and 404), the
// keyboard alone, both colour schemes and a phone. The API is stubbed (fixtures.ts). The web shows
// what the API sent; the stubs stand in for the agents.

const START_FAILED = "The run could not start. Try again.";
const LOST = "The connection to this run was lost. Refresh the page to see where it got to.";
const DAILY_LIMIT = "You've used today's agent runs. It resets at 00:00 UTC.";
const RATE_TOAST = "Too many requests. Try again in 7 s.";

// The plan's load and accept share one copy: a 500 or a 404 is the generic line, a 429 gives the wait.
const PLAN_FAILURES: { failure: Failure; text: string }[] = [
  { failure: SERVER_ERROR, text: "Something went wrong. Try again." },
  { failure: RATE_LIMITED, text: "Too many attempts. Try again in 7 seconds." },
  { failure: NOT_FOUND, text: "Something went wrong. Try again." },
];

const FINISHED = {
  run_id: RUN,
  status: "finished",
  route: ["planner"],
  stop_reason: "done",
  cancelled: false,
  plan_id: PLAN,
};

/** A run that streams a route, one step and a result, then ends. */
function finishedStream(route: Route) {
  return fulfillStream(
    route,
    streamBody([
      { type: "agent.route", route: ["planner"] },
      { type: "agent.step", specialist: "planner", step: 1, cost_musd: 0 },
      { type: "agent.result", specialist: "planner", text: "Day 1: limits, then derivatives." },
      { type: "agent.stopped", stop_reason: "done", cancelled: false, steps: 1, message: null },
    ]),
  );
}

/** The alerts on the page. Next's route announcer is an empty alert too, so it is left out. */
const alerts = (page: Page) => page.locator('[role="alert"]:not(#__next-route-announcer__)');

/** Asks for the goal with the box's own field and button. */
async function ask(page: Page, text: string = GOAL) {
  await askField(page).fill(text);
  await page.getByRole("button", { name: "Ask", exact: true }).click();
}

/** Moves the focus with Tab until `target` has it, failing after a long walk. */
async function tabTo(page: Page, target: Locator) {
  for (let presses = 0; presses < 80; presses += 1) {
    if (await target.evaluate((el) => el === document.activeElement)) return;
    await page.keyboard.press("Tab");
  }
  const focused = await page.evaluate(() => {
    const el = document.activeElement;
    return el ? `${el.tagName.toLowerCase()} "${(el.textContent ?? "").trim().slice(0, 40)}"` : "nothing";
  });
  throw new Error(`the keyboard could not reach the target; focus was on ${focused}`);
}

// Empty and blocked states

test("nothing typed yet: the examples and the runs left show, and Ask stays off until the learner types", async ({
  page,
  api,
}) => {
  await openDashboard(page, api);
  const ask = page.getByRole("button", { name: "Ask", exact: true });
  await expect(examples(page).getByRole("button")).toHaveCount(3);
  await expect(page.getByText("9 of 10 runs left today")).toBeVisible();
  await expect(ask).toBeDisabled();

  await askField(page).fill("   ");
  await expect(ask).toBeDisabled();

  await examples(page).getByRole("button", { name: "Explain backpropagation" }).click();
  await expect(askField(page)).toHaveValue("Explain backpropagation");
  await expect(ask).toBeEnabled();
});

test("with no runs left the box is off and says when the limit resets", async ({ page, api }) => {
  await openDashboard(page, api, NO_RUNS_LEFT);
  await expect(askField(page)).toBeDisabled();
  await expect(page.getByRole("button", { name: "Ask", exact: true })).toBeDisabled();
  await expect(page.getByText("You've used 10 runs today. It resets at 00:00 UTC.")).toBeVisible();
});

test("a run that finishes with nothing to report says Finished and offers no result or plan", async ({
  page,
  api,
}) => {
  await openDashboard(page, api);
  await acceptRunStart(api);
  await api.route(`/agent/runs/${RUN}/stream`, (route) =>
    fulfillStream(
      route,
      streamBody([{ type: "agent.stopped", stop_reason: "done", cancelled: false, steps: 0, message: null }]),
    ),
  );
  await api.json(`/agent/runs/${RUN}`, { ...FINISHED, route: [], plan_id: null });
  await ask(page);

  const panel = page.getByTestId("activity-panel");
  await expect(panel.getByTestId("activity-stop")).toContainText("Finished.");
  await expect(panel.getByTestId("activity-answer")).toHaveCount(0);
  await expect(panel.getByRole("link", { name: "Open plan" })).toHaveCount(0);
  await expect(panel.getByRole("list", { name: "Route" })).toHaveCount(0);
});

test("a plan with no days shows its status and no day cards", async ({ page, api }) => {
  await api.json(`/plans/${PLAN}`, plan("proposed", []));
  await page.goto(`/plans/${PLAN}`);
  await expect(page.getByRole("heading", { name: "Study plan" })).toBeVisible();
  await expect(page.getByTestId("plan-status")).toContainText("Proposed.");
  await expect(page.getByTestId("plan-day")).toHaveCount(0);
  await expect(page.getByRole("button", { name: "Accept" })).toBeVisible();
});

test("the days keep the prerequisite order the API sent, and reviews are marked", async ({ page, api }) => {
  await api.json(`/plans/${PLAN}`, plan("proposed"));
  await page.goto(`/plans/${PLAN}`);
  const days = page.getByTestId("plan-day");
  await expect(days).toHaveCount(DAYS.length);
  const first = await days.nth(0).locator("li").allInnerTexts();
  expect(first).toHaveLength(2);
  expect(first[0]).toMatch(/Review[\s\S]*Limits/);
  expect(first[1]).toMatch(/Learn[\s\S]*Derivative/);
  await expect(days.nth(1)).toContainText("Day 2");
});

// The ask box and the palette

test("the palette lists Ask Synapse where the box is shown, and it opens the box", async ({ page, api }) => {
  await openDashboard(page, api);
  await expect(page.getByTestId("ask-box")).toBeVisible();
  await page.keyboard.press("Control+k");
  const search = page.getByRole("combobox", { name: "Search topics, concepts and actions" });
  await expect(search).toBeFocused();
  await search.fill("ask");
  await page.getByRole("option", { name: "Ask Synapse" }).click();
  await expect(page).toHaveURL(/\/#ask$/);
  await expect(page.getByTestId("ask-box")).toBeVisible();
});

test("the palette does not list Ask Synapse where the box is hidden", async ({ page, api }) => {
  // The palette reads the same allowance the box does; wait for it so "not listed" is not a race.
  const allowance = page.waitForResponse((response) => response.url().includes("/v1/agent/allowance"));
  await openDashboard(page, api, { ...ALLOWED, available: false });
  await allowance;
  await expect(page.getByRole("heading", { name: "Dashboard" })).toBeVisible();
  await page.keyboard.press("Control+k");
  const search = page.getByRole("combobox", { name: "Search topics, concepts and actions" });
  await expect(search).toBeFocused();
  await search.fill("ask");
  await expect(page.getByRole("option", { name: "Ask Synapse" })).toHaveCount(0);
});

// Failures

for (const failure of FAILURES) {
  test(`a ${failure.status} starting a run says it did not start, keeps the request, and the next ask starts`, async ({
    page,
    api,
  }) => {
    await openDashboard(page, api);
    let starts = 0;
    await api.route(
      "/agent/runs",
      unlessPreflight((route) => {
        if (route.request().method() !== "POST") return route.fallback();
        starts += 1;
        if (starts === 1) return problem(route, failure);
        return route.fulfill({ status: 202, json: { run_id: RUN, status: "queued" }, headers: cors(route) });
      }),
    );
    await api.route(`/agent/runs/${RUN}/stream`, (route) => finishedStream(route));
    await api.json(`/agent/runs/${RUN}`, FINISHED);

    await ask(page);
    await expect(alerts(page)).toContainText(START_FAILED);
    await expect(askField(page)).toHaveValue(GOAL);
    await expect(page.getByRole("button", { name: "Ask", exact: true })).toBeEnabled();
    if (failure.status === 429) await expect(page.getByText(RATE_TOAST)).toBeVisible();

    await ask(page);
    await expect(page.getByTestId("activity-answer")).toContainText("Day 1: limits, then derivatives.");
    expect(starts).toBe(2);
  });
}

test("a run that hits the daily limit says when it resets and turns the box off", async ({ page, api }) => {
  await openDashboard(page, api);
  await api.route(
    "/agent/runs",
    unlessPreflight((route) =>
      route.request().method() === "POST"
        ? problem(route, { status: 429, code: "agent_daily_limit" })
        : route.fallback(),
    ),
  );
  await ask(page);
  await expect(alerts(page)).toContainText(DAILY_LIMIT);
  await expect(askField(page)).toBeDisabled();
  await expect(page.getByRole("button", { name: "Ask", exact: true })).toBeDisabled();
});

for (const failure of FAILURES) {
  test(`a ${failure.status} on the run's stream says the connection was lost and offers no Stop`, async ({
    page,
    api,
  }) => {
    await openDashboard(page, api);
    await acceptRunStart(api);
    await api.route(`/agent/runs/${RUN}/stream`, (route) => problem(route, failure));

    await ask(page);
    const panel = page.getByTestId("activity-panel");
    await expect(panel.getByRole("alert")).toHaveText(LOST);
    await expect(panel.getByRole("button", { name: "Stop" })).toHaveCount(0);
  });
}

for (const failure of FAILURES) {
  test(`a ${failure.status} reading the allowance hides the ask box and the dashboard still loads`, async ({
    page,
    api,
  }) => {
    await api.route("/agent/allowance", (route) => problem(route, failure));
    await api.json("/dashboard", WITH_TOPIC);
    await page.goto("/");
    await expect(page.getByRole("heading", { name: "Dashboard" })).toBeVisible();
    await expect(page.getByTestId("ask-box")).toHaveCount(0);
  });
}

test("a Stop that fails leaves the run going and the Stop button in place to try again", async ({
  page,
  api,
}) => {
  await openDashboard(page, api);
  await acceptRunStart(api);
  // The run keeps streaming a route and a step; the connection reopens and nothing ends it.
  await api.route(`/agent/runs/${RUN}/stream`, (route) =>
    fulfillStream(route, streamBody([{ type: "agent.route", route: ["map"] }])),
  );
  let cancels = 0;
  await api.route(
    `/agent/runs/${RUN}/cancel`,
    unlessPreflight((route) => {
      cancels += 1;
      return problem(route, SERVER_ERROR);
    }),
  );

  await ask(page);
  const stop = page.getByRole("button", { name: "Stop" });
  await expect(stop).toBeVisible();
  await stop.click();
  await expect.poll(() => cancels).toBe(1);
  await expect(stop).toBeVisible();
  await stop.click();
  await expect.poll(() => cancels).toBe(2);
  await expect(stop).toBeVisible();
});

for (const { failure, text } of PLAN_FAILURES) {
  test(`a ${failure.status} opening the plan says it cannot be loaded`, async ({ page, api }) => {
    await api.route(`/plans/${PLAN}`, (route) => problem(route, failure));
    await page.goto(`/plans/${PLAN}`);
    await expect(alerts(page)).toHaveText(text);
    await expect(page.getByTestId("plan-day")).toHaveCount(0);
  });

  test(`a ${failure.status} accepting the plan says so, keeps it proposed, and the next accept works`, async ({
    page,
    api,
  }) => {
    await api.json(`/plans/${PLAN}`, plan("proposed"));
    let accepts = 0;
    await api.route(
      `/plans/${PLAN}/accept`,
      unlessPreflight((route) => {
        accepts += 1;
        if (accepts === 1) return problem(route, failure);
        return route.fulfill({ json: plan("accepted"), headers: cors(route) });
      }),
    );
    await page.goto(`/plans/${PLAN}`);
    await page.getByRole("button", { name: "Accept" }).click();
    await expect(alerts(page)).toHaveText(text);
    await expect(page.getByTestId("plan-status")).toContainText("Proposed.");
    await expect(page.getByRole("button", { name: "Accept" })).toBeEnabled();

    await page.getByRole("button", { name: "Accept" }).click();
    await expect(page.getByTestId("plan-status")).toHaveText(/Accepted/);
    expect(accepts).toBe(2);
  });
}

test("Ask again opens the ask box with the goal and the dates filled in", async ({ page, api }) => {
  await api.json(`/plans/${PLAN}`, plan("proposed"));
  await api.json("/dashboard", WITH_TOPIC);
  await api.json("/agent/allowance", ALLOWED);
  await page.goto(`/plans/${PLAN}`);
  await page.getByRole("link", { name: "Ask again" }).click();

  await expect(page).toHaveURL(/\/\?ask=.*#ask$/);
  await expect(askField(page)).toHaveValue(GOAL);
  await expect(page.locator("#ask-due")).toHaveValue(DUE);
  await expect(page.locator("#ask-minutes")).toHaveValue("60");
});

// Keyboard, colour schemes and a phone

test("the whole path works from the keyboard: the example, the ask, the result, the plan and Accept", async ({
  page,
  api,
}) => {
  await openDashboard(page, api);
  await acceptRunStart(api);
  await api.route(`/agent/runs/${RUN}/stream`, (route) => finishedStream(route));
  await api.json(`/agent/runs/${RUN}`, FINISHED);
  await api.json(`/plans/${PLAN}`, plan("proposed"));
  await api.route(`/plans/${PLAN}/accept`, (route) =>
    route.request().method() === "OPTIONS"
      ? route.fulfill({ status: 204, headers: cors(route) })
      : route.fulfill({ json: plan("accepted"), headers: cors(route) }),
  );

  // Tab from the field to an example, and Enter fills the field with it.
  await askField(page).focus();
  await tabTo(page, examples(page).getByRole("button", { name: "Explain backpropagation" }));
  await page.keyboard.press("Enter");
  await expect(askField(page)).toHaveValue("Explain backpropagation");

  // Replace the text from the keyboard and submit with Enter in the field.
  await askField(page).focus();
  await page.keyboard.press("Control+a");
  await page.keyboard.type(GOAL);
  await page.keyboard.press("Enter");

  // The activity panel takes the focus, and its result is reached by Tab.
  const panel = page.getByTestId("activity-panel");
  await expect(panel.getByRole("heading", { name: "Activity" })).toBeFocused();
  await expect(panel.getByTestId("activity-answer")).toContainText("Day 1: limits, then derivatives.");
  // The link is focused directly: WebKit's default Tab order skips links (Option+Tab reaches them
  // on macOS), while Chromium and Edge reach it with Tab. The buttons on both screens use Tab.
  const openPlan = panel.getByRole("link", { name: "Open plan" });
  await expect(openPlan).toBeVisible();
  await openPlan.focus();
  await page.keyboard.press("Enter");

  await expect(page).toHaveURL(new RegExp(`/plans/${PLAN}$`));
  await tabTo(page, page.getByRole("button", { name: "Accept" }));
  await page.keyboard.press("Enter");
  await expect(page.getByTestId("plan-status")).toHaveText(/Accepted/);
});

for (const scheme of ["light", "dark"] as const) {
  test(`the ask box with a stopped run and the plan view have no axe violations in ${scheme} mode`, async ({
    page,
    api,
  }) => {
    await useScheme(page, scheme);
    await openDashboard(page, api);
    await acceptRunStart(api);
    await api.route(`/agent/runs/${RUN}/stream`, (route) =>
      fulfillStream(
        route,
        streamBody([
          { type: "agent.route", route: ["map", "planner"] },
          { type: "agent.partial", specialist: "map", text: "Derivatives need limits." },
          { type: "agent.stopped", stop_reason: "max_steps", cancelled: false, steps: 8, message: null },
        ]),
      ),
    );
    await api.json(`/agent/runs/${RUN}`, { ...FINISHED, stop_reason: "max_steps", plan_id: null });
    await ask(page);
    await expect(page.getByTestId("activity-stop")).toBeVisible();
    expect(await axeViolations(page, '[data-testid="ask-box"]')).toEqual([]);

    await api.json(`/plans/${PLAN}`, plan("proposed"));
    await page.goto(`/plans/${PLAN}`);
    await expect(page.getByTestId("plan-day").first()).toBeVisible();
    expect(await axeViolations(page)).toEqual([]);
  });
}

test("on a phone the ask box fits, a run's panel fits, and the plan days stack in one column", async ({
  page,
  api,
}) => {
  await page.setViewportSize(PHONE);
  await openDashboard(page, api);
  await expect(askField(page)).toBeVisible();
  expect(await sidewaysScroll(page)).toBe(0);
  expect(await smallTargets(page)).toEqual([]);

  await acceptRunStart(api);
  await api.route(`/agent/runs/${RUN}/stream`, (route) => finishedStream(route));
  await api.json(`/agent/runs/${RUN}`, FINISHED);
  await ask(page);
  const panel = page.getByTestId("activity-panel");
  await expect(panel.getByRole("link", { name: "Open plan" })).toBeVisible();
  expect(await sidewaysScroll(page)).toBe(0);
  expect(await smallTargets(page)).toEqual([]);

  await api.json(`/plans/${PLAN}`, plan("proposed"));
  await page.goto(`/plans/${PLAN}`);
  const days = page.getByTestId("plan-day");
  await expect(days).toHaveCount(2);
  const first = await days.nth(0).boundingBox();
  const second = await days.nth(1).boundingBox();
  expect(first && second).toBeTruthy();
  expect(second!.y).toBeGreaterThan(first!.y + first!.height - 1);
  expect(Math.abs(second!.x - first!.x)).toBeLessThan(1);
  expect(await sidewaysScroll(page)).toBe(0);
  expect(await smallTargets(page)).toEqual([]);
});
