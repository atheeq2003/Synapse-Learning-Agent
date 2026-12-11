import { cors, expect, test } from "./fixtures";
import {
  GRADIENTS,
  QUESTION,
  offer,
  openAttention,
  review,
} from "./refresh-stubs";

// The API is stubbed (see fixtures.ts). The learner opens Attention, which needs Vanishing gradients
// (Fading). The tutor panel offers a refresh of it first: "Refresh first" runs its one review inside
// the panel and the panel is the concept again; "Skip" starts Attention as normal.

test("refresh first runs the prerequisite's review inside the panel, then the panel is the concept again", async ({ page, api }) => {
  const counter = { streams: 0 };
  const answered: string[] = [];
  await api.json("/concepts/*/refresh-offer", offer);
  await api.json(`/concepts/${GRADIENTS}/refresh-review`, review);
  await api.route(`/reviews/${GRADIENTS}/questions/${QUESTION}/answer`, (route) => {
    if (route.request().method() === "OPTIONS") return route.fulfill({ status: 204, headers: cors(route) });
    answered.push(route.request().url());
    return route.fulfill({
      json: { answer_id: "99999999-9999-4999-8999-999999999999", status: "graded", passed: true, state: "learned" },
      headers: cors(route),
    });
  });

  await openAttention(page, api, counter);
  const card = page.getByTestId("refresh-offer");
  await expect(card).toContainText("Vanishing gradients is Fading. Refresh it first? About 2 minutes.");
  await expect(card.getByTestId("refresh-offer-chip")).toBeVisible();

  await card.getByRole("button", { name: "Refresh first" }).click();
  await expect(page.getByText("What does a vanishing gradient do to early layers?")).toBeVisible();
  await page.getByRole("radio").first().click();
  await page.getByRole("button", { name: "Guessing" }).click();
  await page.getByRole("button", { name: "Submit" }).click();
  await page.getByRole("button", { name: "Finish" }).click();

  await expect(page.getByRole("status").filter({ hasText: "Refreshed Vanishing gradients." })).toBeVisible();
  // The answer went to the prerequisite, and the thread is still there under the panel.
  expect(answered).toHaveLength(1);
  expect(answered[0]).toContain(`/reviews/${GRADIENTS}/questions/${QUESTION}/answer`);
  await expect(page.getByTestId("tutor-messages")).toBeVisible();

  // Leaving the panel reloads the map, so the prerequisite shows its new state.
  expect(counter.streams).toBe(1);
  await page.getByRole("button", { name: "Close the tutor" }).click();
  await expect.poll(() => counter.streams).toBe(2);
});

test("skip starts the concept as normal and asks for no review", async ({ page, api }) => {
  const reviewCalls: string[] = [];
  await api.json("/concepts/*/refresh-offer", offer);
  await api.route(`/concepts/${GRADIENTS}/refresh-review`, (route) => {
    reviewCalls.push(route.request().url());
    return route.fulfill({ json: review, headers: cors(route) });
  });

  await openAttention(page, api);
  await expect(page.getByTestId("refresh-offer")).toBeVisible();
  await page.getByRole("button", { name: "Skip" }).click();

  await expect(page.getByTestId("refresh-offer")).toHaveCount(0);
  await expect(page.getByTestId("tutor-messages").getByText("Hello")).toBeVisible();
  expect(reviewCalls).toHaveLength(0);
});

test("with no choice taken, the first explanation still streams below the card", async ({ page, api }) => {
  await api.json("/concepts/*/refresh-offer", offer);

  await openAttention(page, api);
  await expect(page.getByTestId("refresh-offer")).toBeVisible();
  await expect(page.getByTestId("tutor-messages").getByText("Hello")).toBeVisible();
});
