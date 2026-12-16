import { expect, test } from "./fixtures";

// The accepted study plan on the home page, with the API stubbed: the day to do now, its items in
// plan order, and no card when no plan is accepted. Viewing the card changes nothing.

const TOPIC = "11111111-1111-4111-8111-111111111111";
const CONCEPT = "33333333-3333-4333-8333-333333333333";
const LIMITS = "55555555-5555-4555-8555-555555555555";
const DERIVATIVE = "66666666-6666-4666-8666-666666666666";

const WITH_TOPIC = {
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

const TODAY = new Date().toISOString().slice(0, 10);

const ACCEPTED_PLAN = {
  plan: {
    id: "77777777-7777-4777-8777-777777777777",
    run_id: null,
    status: "accepted",
    goal: "Learn derivatives",
    due_on: TODAY,
    daily_minutes: 60,
    start_on: TODAY,
    accepted_at: "2026-12-15T09:00:00Z",
    days: [
      {
        day: 1,
        on: TODAY,
        items: [
          { concept_id: LIMITS, name: "Limits", kind: "review", minutes: 15 },
          { concept_id: DERIVATIVE, name: "Derivative", kind: "learn", minutes: 30 },
        ],
      },
    ],
  },
  next_day: {
    day: 1,
    on: TODAY,
    items: [
      { concept_id: LIMITS, name: "Limits", kind: "review", minutes: 15 },
      { concept_id: DERIVATIVE, name: "Derivative", kind: "learn", minutes: 30 },
    ],
  },
};

test("the home page shows the accepted plan's day to do now", async ({ page, api }) => {
  await api.json("/dashboard", WITH_TOPIC);
  await api.json("/plans/current", ACCEPTED_PLAN);
  await page.goto("/");

  const card = page.getByTestId("plan-card");
  await expect(page.getByRole("heading", { name: "Today in your plan" })).toBeVisible();
  await expect(card).toContainText("Day 1 of 1, about 45 min");
  await expect(card).toContainText("Review: Limits");
  await expect(card).toContainText("Learn: Derivative");
});

test("with no accepted plan there is no plan card and no alert", async ({ page, api }) => {
  await api.json("/dashboard", WITH_TOPIC);
  await api.json("/plans/current", null);
  await page.goto("/");

  await expect(page.getByRole("heading", { name: "Dashboard" })).toBeVisible();
  await expect(page.getByTestId("plan-card")).toHaveCount(0);
  await expect(page.getByRole("alert").filter({ hasText: /\S/ })).toHaveCount(0);
});
