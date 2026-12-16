import { expect, test } from "./fixtures";

// The practice counter on the home page, with the API stubbed: the count in days, the zero state,
// and a failed count that leaves the rest of the page up. It never warns. The route announcer is
// an empty alert on every page, so only alerts with text count.

const TOPIC = "11111111-1111-4111-8111-111111111111";
const CONCEPT = "33333333-3333-4333-8333-333333333333";

const WITH_TOPIC = {
  due_reviews: 0,
  next_review_at: null,
  next_steps: [],
  topics: [
    {
      topic_id: TOPIC,
      concept_id: CONCEPT,
      name: "Transformers",
      created_at: "2026-12-05T10:00:00Z",
      map_ready: false,
      counts: { learned: 0, fading: 0, learning: 0, unknown: 0, total: 0 },
    },
  ],
  graph: [],
  pending_grades: [],
  guided: [],
};

test("the home page shows the practice count in days under its heading", async ({ page, api }) => {
  await api.json("/dashboard", WITH_TOPIC);
  await api.json("/streak*", { days: 3 });
  await page.goto("/");

  await expect(page.getByRole("heading", { name: "Dashboard" })).toBeVisible();
  await expect(page.getByTestId("streak-counter")).toHaveText("3 days in a row");
});

test("with no practice yet the counter says so, and nothing warns or nags", async ({
  page,
  api,
}) => {
  await api.json("/dashboard", WITH_TOPIC);
  await api.json("/streak*", { days: 0 });
  await page.goto("/");

  await expect(page.getByTestId("streak-counter")).toHaveText("No days in a row yet");
  await expect(page.getByRole("alert").filter({ hasText: /\S/ })).toHaveCount(0);
  await expect(page.getByText(/break|don't lose|keep your/i)).toHaveCount(0);
});

test("a failed count leaves the counter out and the rest of the page works", async ({
  page,
  api,
}) => {
  await api.json("/dashboard", WITH_TOPIC);
  await api.json("/streak*", { code: "internal", title: "Failed", status: 500 }, 500);
  await page.goto("/");

  await expect(page.getByRole("heading", { name: "Dashboard" })).toBeVisible();
  await expect(page.getByTestId("streak-counter")).toHaveCount(0);
  await expect(page.getByRole("alert").filter({ hasText: /\S/ })).toHaveCount(0);
  await expect(page.getByRole("heading", { name: "Your topics" })).toBeVisible();
});
