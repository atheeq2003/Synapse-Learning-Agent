import type { Page, Route } from "@playwright/test";

import { type Api, type Handler, cors } from "./fixtures";

// Shared stubs for the ask box, the activity panel and the plan view. The API is faked through the
// shared fixture (fixtures.ts), so a run, a plan and a failure are all described here, in the API's
// own shapes. The web renders what these stubs send; nothing here decides a route, a stop or a day.

export const RUN = "99999999-9999-4999-8999-999999999999";
export const PLAN = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa";
export const DERIVATIVE = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb";
export const LIMITS = "cccccccc-cccc-4ccc-8ccc-cccccccccccc";
export const TOPIC = "11111111-1111-4111-8111-111111111111";
export const CONCEPT = "33333333-3333-4333-8333-333333333333";
export const GOAL = "Learn derivatives in two weeks";

export const TODAY = new Date().toISOString().slice(0, 10);
export const DUE = new Date(Date.now() + 14 * 24 * 60 * 60 * 1000).toISOString().slice(0, 10);

export const ALLOWED = {
  available: true,
  runs_left: 9,
  max_runs: 10,
  resets_at: "2027-01-01T00:00:00Z",
};

export const NO_RUNS_LEFT = { ...ALLOWED, runs_left: 0 };

export const WITH_TOPIC = {
  due_reviews: 0,
  next_review_at: null,
  next_steps: [],
  topics: [
    {
      topic_id: TOPIC,
      concept_id: CONCEPT,
      name: "Calculus",
      created_at: "2026-12-05T10:00:00Z",
      map_ready: false,
      counts: { learned: 0, fading: 0, learning: 0, unknown: 0, total: 0 },
    },
  ],
  graph: [],
  pending_grades: [],
  guided: [],
};

export const DAYS = [
  {
    day: 1,
    on: TODAY,
    items: [
      { concept_id: LIMITS, name: "Limits", kind: "review", minutes: 15 },
      { concept_id: DERIVATIVE, name: "Derivative", kind: "learn", minutes: 45 },
    ],
  },
  {
    day: 2,
    on: null,
    items: [{ concept_id: DERIVATIVE, name: "Derivative", kind: "learn", minutes: 60 }],
  },
];

/** A stored plan in the API's shape. `days` may be empty to show a plan with nothing scheduled. */
export function plan(
  status: "proposed" | "accepted" | "discarded",
  days: typeof DAYS | [] = DAYS,
) {
  return {
    id: PLAN,
    run_id: RUN,
    status,
    goal: GOAL,
    due_on: DUE,
    daily_minutes: 60,
    start_on: TODAY,
    accepted_at: status === "accepted" ? "2026-12-15T09:00:00Z" : null,
    days,
  };
}

const frame = (event: Record<string, unknown>) =>
  `event: ${String(event.type)}\ndata: ${JSON.stringify({ v: 1, ...event })}\n\n`;

/** A finished event stream: `retry` first, then one frame per event. */
export function streamBody(events: Record<string, unknown>[]) {
  return `retry: 100\n\n${events.map(frame).join("")}`;
}

export async function fulfillStream(route: Route, body: string) {
  return route.fulfill({
    status: 200,
    contentType: "text/event-stream",
    headers: cors(route, { "cache-control": "no-cache" }),
    body,
  });
}

/** One failure the API can answer with: the status, the problem code and the wait on a 429. */
export type Failure = { status: number; code: string; retryAfter?: number };

export const SERVER_ERROR: Failure = { status: 500, code: "internal_error" };
export const RATE_LIMITED: Failure = { status: 429, code: "rate_limited", retryAfter: 7 };
export const NOT_FOUND: Failure = { status: 404, code: "not_found" };

/** The three failures every stubbed call is checked against. */
export const FAILURES: Failure[] = [SERVER_ERROR, RATE_LIMITED, NOT_FOUND];

/** An error answer in the API's problem shape, with Retry-After on a 429. */
export function problem(route: Route, failure: Failure) {
  return route.fulfill({
    status: failure.status,
    contentType: "application/problem+json",
    headers: cors(route, failure.retryAfter === undefined ? {} : { "retry-after": String(failure.retryAfter) }),
    body: JSON.stringify({ code: failure.code, title: "Failed", status: failure.status }),
  });
}

/** Answers the browser's preflight before a cross-origin POST, and hands every other request on. */
export function unlessPreflight(handler: Handler): Handler {
  return (route) =>
    route.request().method() === "OPTIONS" ? route.fulfill({ status: 204, headers: cors(route) }) : handler(route);
}

/** The run starts (202) and the browser sends back the key it picked; the answer is a queued run. */
export function acceptRunStart(api: Api, onStart?: (body: unknown) => void) {
  return api.route(
    "/agent/runs",
    unlessPreflight((route) => {
      if (route.request().method() !== "POST") return route.fallback();
      onStart?.(route.request().postDataJSON());
      return route.fulfill({ status: 202, json: { run_id: RUN, status: "queued" }, headers: cors(route) });
    }),
  );
}

/** Opens the dashboard with a topic, the ask box allowed, and the learner's runs left. */
export async function openDashboard(page: Page, api: Api, allowance = ALLOWED) {
  await api.json("/dashboard", WITH_TOPIC);
  await api.json("/agent/allowance", allowance);
  await page.goto("/");
}

/** The ask box's text field, by its label. */
export const askField = (page: Page) => page.getByLabel("What do you want to do?");

/** The examples group under the ask box. */
export const examples = (page: Page) => page.getByRole("group", { name: "Examples" });
