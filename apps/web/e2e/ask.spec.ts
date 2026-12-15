import { type Page } from "@playwright/test";

import { axeViolations } from "./a11y";
import {
  DUE,
  GOAL,
  PLAN,
  RUN,
  WITH_TOPIC,
  acceptRunStart,
  askField,
  fulfillStream,
  openDashboard,
  plan,
  streamBody,
} from "./ask-stubs";
import { type Api, cors, expect, test } from "./fixtures";

// The ask box, the activity panel and the plan view, with the API stubbed through the shared
// fixture. A learner asks, watches the route and the steps, reads the result, opens the plan the run
// stored and accepts it. The web renders what the API sends; the stubs stand in for the agents.

async function openDashboardWithBox(page: Page, api: Api) {
  await openDashboard(page, api);
  await expect(page.getByTestId("ask-box")).toBeVisible();
}

test("ask → route → steps → result → open and accept the stored plan", async ({ page, api }) => {
  await openDashboardWithBox(page, api);
  let started: unknown = null;
  await acceptRunStart(api, (body) => (started = body));
  await api.route(`/agent/runs/${RUN}/stream`, (route) =>
    fulfillStream(
      route,
      streamBody([
        { type: "agent.route", route: ["planner"] },
        { type: "agent.step", specialist: "planner", step: 1, cost_musd: 0 },
        { type: "agent.tool", specialist: "planner", step: 1, tool: "read_base_map", result_chars: 80 },
        { type: "agent.result", specialist: "planner", text: "Day 1: limits, then derivatives." },
        { type: "agent.stopped", stop_reason: "done", cancelled: false, steps: 1, message: null },
      ]),
    ),
  );
  await api.json(`/agent/runs/${RUN}`, {
    run_id: RUN,
    status: "finished",
    route: ["planner"],
    stop_reason: "done",
    cancelled: false,
    plan_id: PLAN,
  });
  await api.json(`/plans/${PLAN}`, plan("proposed"));
  let accepted = false;
  await api.route(`/plans/${PLAN}/accept`, (route) => {
    if (route.request().method() === "OPTIONS") return route.fulfill({ status: 204, headers: cors(route) });
    accepted = true;
    return route.fulfill({ json: plan("accepted"), headers: cors(route) });
  });

  await askField(page).fill(GOAL);
  await page.getByRole("button", { name: "Ask", exact: true }).click();

  const panel = page.getByTestId("activity-panel");
  await expect(panel.getByRole("list", { name: "Route" })).toContainText("Plan");
  await expect(panel.getByTestId("activity-steps")).toContainText("Looking at your map…");
  await expect(panel.getByTestId("activity-answer")).toContainText("Day 1: limits, then derivatives.");
  await expect(panel.getByRole("button", { name: "Stop" })).toHaveCount(0);
  await panel.getByRole("link", { name: "Open plan" }).click();

  await expect(page).toHaveURL(new RegExp(`/plans/${PLAN}$`));
  await expect(page.getByRole("heading", { name: "Study plan" })).toBeVisible();
  const days = page.getByTestId("plan-day");
  await expect(days).toHaveCount(2);
  await expect(days.first().getByText("Review", { exact: true })).toBeVisible();
  await page.getByRole("button", { name: "Accept" }).click();
  await expect(page.getByTestId("plan-status")).toHaveText(/Accepted/);
  expect(accepted).toBe(true);

  expect(started).toMatchObject({
    request: GOAL,
    plan: { due_on: DUE, daily_minutes: 60 },
  });
});

test("the ask box is hidden when agents are not available for the learner", async ({ page, api }) => {
  await api.json("/dashboard", WITH_TOPIC);
  await page.goto("/");
  await expect(page.getByRole("heading", { name: "Dashboard" })).toBeVisible();
  await expect(page.getByTestId("ask-box")).toHaveCount(0);
});

test("a stopped run keeps the Stop button until it ends, and Stop is reachable by keyboard", async ({
  page,
  api,
}) => {
  await openDashboardWithBox(page, api);
  await api.route("/agent/runs", (route) => {
    if (route.request().method() === "OPTIONS") return route.fulfill({ status: 204, headers: cors(route) });
    return route.fulfill({ status: 202, json: { run_id: RUN, status: "running" }, headers: cors(route) });
  });
  // The first read streams a route and a step, then the connection drops and never returns.
  let reads = 0;
  await api.route(`/agent/runs/${RUN}/stream`, (route) => {
    reads += 1;
    if (reads === 1) {
      return fulfillStream(route, streamBody([{ type: "agent.route", route: ["map"] }]));
    }
    return route.abort();
  });
  let cancelled = false;
  await api.route(`/agent/runs/${RUN}/cancel`, (route) => {
    if (route.request().method() === "OPTIONS") return route.fulfill({ status: 204, headers: cors(route) });
    cancelled = true;
    return route.fulfill({
      json: { run_id: RUN, status: "finished", route: ["map"], stop_reason: "done", cancelled: true, plan_id: null },
      headers: cors(route),
    });
  });

  await askField(page).fill("Learn derivatives");
  await page.getByRole("button", { name: "Ask", exact: true }).click();
  const stop = page.getByRole("button", { name: "Stop" });
  await expect(stop).toBeVisible();
  await stop.focus();
  await page.keyboard.press("Enter");
  await expect.poll(() => cancelled).toBe(true);
});

test("a run stopped early names the reason and labels its answer as partial", async ({ page, api }) => {
  await openDashboardWithBox(page, api);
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
  await api.json(`/agent/runs/${RUN}`, {
    run_id: RUN,
    status: "finished",
    route: ["map", "planner"],
    stop_reason: "max_steps",
    cancelled: false,
    plan_id: null,
  });
  await askField(page).fill("Learn derivatives");
  await page.getByRole("button", { name: "Ask", exact: true }).click();
  const panel = page.getByTestId("activity-panel");
  await expect(panel.getByTestId("activity-stop")).toContainText("Stopped at the step limit.");
  await expect(panel.getByRole("heading", { name: "Partial result" })).toBeVisible();
  await expect(panel.getByTestId("activity-answer")).toContainText("Derivatives need limits.");
  await expect(panel.getByRole("link", { name: "Open plan" })).toHaveCount(0);
});

test("the ask box and the plan view have no axe violations", async ({ page, api }) => {
  await openDashboardWithBox(page, api);
  expect(await axeViolations(page, '[data-testid="ask-box"]')).toEqual([]);
  await api.json(`/plans/${PLAN}`, plan("proposed"));
  await page.goto(`/plans/${PLAN}`);
  await expect(page.getByTestId("plan-day").first()).toBeVisible();
  expect(await axeViolations(page)).toEqual([]);
});

test("a discarded plan stays in the learner's history and offers Ask again", async ({ page, api }) => {
  await api.json(`/plans/${PLAN}`, plan("proposed"));
  let discarded = false;
  await api.route(`/plans/${PLAN}/discard`, (route) => {
    if (route.request().method() === "OPTIONS") return route.fulfill({ status: 204, headers: cors(route) });
    discarded = true;
    return route.fulfill({ json: plan("discarded"), headers: cors(route) });
  });
  await page.goto(`/plans/${PLAN}`);
  await page.getByRole("button", { name: "Discard" }).click();
  await expect(page.getByTestId("plan-status")).toHaveText("This plan was discarded.");
  await expect(page.getByRole("button", { name: "Accept" })).toHaveCount(0);
  await expect(page.getByRole("link", { name: "Ask again" })).toHaveAttribute(
    "href",
    new RegExp(`/\\?ask=.*&due=${DUE}&minutes=60#ask$`),
  );
  expect(discarded).toBe(true);
});
