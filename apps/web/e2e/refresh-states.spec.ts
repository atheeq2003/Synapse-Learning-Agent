import AxeBuilder from "@axe-core/playwright";
import type { Locator } from "@playwright/test";

import { expect, test } from "./fixtures";
import {
  GRADIENTS,
  QUESTION,
  failWith,
  offer,
  openAttention,
  review,
  tabTo,
} from "./refresh-stubs";

// The API is stubbed (see fixtures.ts). These cover the refresh offer's other states: no offer, a
// refresh with nothing to serve, the failures, the keyboard, both colour modes and a phone.

const TUTOR = '[data-testid="tutor-panel"]';
const ANSWER = `/reviews/${GRADIENTS}/questions/${QUESTION}/answer`;

test.describe("without an offer", () => {
  test("a concept with no weak prerequisite shows no card and streams the first explanation", async ({ page, api }) => {
    // The fixture's default offer is null: nothing is weak, so nothing is offered.
    await openAttention(page, api);

    await expect(page.getByTestId("tutor-messages").getByText("Hello")).toBeVisible();
    await expect(page.getByTestId("refresh-offer")).toHaveCount(0);
    await expect(page.getByRole("button", { name: "Refresh first" })).toHaveCount(0);
  });

  test("a refresh with no review left to serve closes the card without an error", async ({ page, api }) => {
    await api.json("/concepts/*/refresh-offer", offer);
    await api.json(`/concepts/${GRADIENTS}/refresh-review`, { ...review, item: null });

    await openAttention(page, api);
    await page.getByRole("button", { name: "Refresh first" }).click();

    await expect(page.getByTestId("refresh-offer")).toHaveCount(0);
    await expect(page.getByTestId("refresh-review")).toHaveCount(0);
    await expect(page.getByTestId("tutor-messages").getByText("Hello")).toBeVisible();
    await expect(page.getByTestId("tutor-panel").getByRole("alert")).toHaveCount(0);
    await expect(page.getByRole("status").filter({ hasText: "Refreshed" })).toHaveCount(0);
  });
});

test.describe("failures", () => {
  for (const status of [404, 500]) {
    test(`an offer that fails with ${status} shows no card and the concept still opens`, async ({ page, api }) => {
      await failWith(api, "/concepts/*/refresh-offer", status, status === 404 ? "not_found" : "internal_error");

      await openAttention(page, api);

      await expect(page.getByTestId("tutor-messages").getByText("Hello")).toBeVisible();
      await expect(page.getByTestId("refresh-offer")).toHaveCount(0);
      await expect(page.getByTestId("tutor-panel").getByRole("alert")).toHaveCount(0);
    });
  }

  test("a rate limit on the review shows the wait and keeps the offer", async ({ page, api }) => {
    await api.json("/concepts/*/refresh-offer", offer);
    await failWith(api, `/concepts/${GRADIENTS}/refresh-review`, 429, "rate_limited", { "retry-after": "30" });

    await openAttention(page, api);
    const card = page.getByTestId("refresh-offer");
    await card.getByRole("button", { name: "Refresh first" }).click();

    await expect(card.getByRole("alert")).toHaveText("Too many attempts. Try again in 30 seconds.");
    await expect(card.getByRole("button", { name: "Refresh first" })).toBeVisible();
    await expect(card.getByRole("button", { name: "Skip" })).toBeVisible();
  });

  test("a missing review (404) shows a retry message and keeps the offer", async ({ page, api }) => {
    await api.json("/concepts/*/refresh-offer", offer);
    await failWith(api, `/concepts/${GRADIENTS}/refresh-review`, 404, "not_found");

    await openAttention(page, api);
    const card = page.getByTestId("refresh-offer");
    await card.getByRole("button", { name: "Refresh first" }).click();

    await expect(card.getByRole("alert")).toHaveText("Something went wrong. Try again.");
    await expect(card.getByRole("button", { name: "Refresh first" })).toBeVisible();
  });

  test("a grading failure (500) keeps the review open with a message and records nothing", async ({ page, api }) => {
    await api.json("/concepts/*/refresh-offer", offer);
    await api.json(`/concepts/${GRADIENTS}/refresh-review`, review);
    await failWith(api, ANSWER, 500, "internal_error");

    await openAttention(page, api);
    await page.getByRole("button", { name: "Refresh first" }).click();
    await page.getByRole("radio").first().click();
    await page.getByRole("button", { name: "Guessing" }).click();
    await page.getByRole("button", { name: "Submit" }).click();

    const reviewCard = page.getByTestId("refresh-review");
    await expect(reviewCard.getByTestId("check-result")).toHaveText("Something went wrong. Try again.");
    await expect(reviewCard.getByRole("button", { name: "Submit" })).toBeVisible();
    await expect(page.getByRole("status").filter({ hasText: "Refreshed" })).toHaveCount(0);
  });
});

test.describe("keyboard", () => {
  test("keyboard only: refresh first, answer the review, finish, and the concept is back", async ({ page, api }) => {
    await api.json("/concepts/*/refresh-offer", offer);
    await api.json(`/concepts/${GRADIENTS}/refresh-review`, review);
    await api.json(ANSWER, { answer_id: "99999999-9999-4999-8999-999999999999", status: "graded", passed: true, state: "learned" });

    await openAttention(page, api);
    await expect(page.getByTestId("refresh-offer")).toBeVisible();
    await tabTo(page, page.getByRole("button", { name: "Refresh first" }));
    await page.keyboard.press("Enter");

    await expect(page.getByText("What does a vanishing gradient do to early layers?")).toBeVisible();
    await tabTo(page, page.getByRole("radio").first());
    await page.keyboard.press("Space");
    await tabTo(page, page.getByRole("button", { name: "Guessing" }));
    await page.keyboard.press("Enter");
    await tabTo(page, page.getByRole("button", { name: "Submit" }));
    await page.keyboard.press("Enter");
    await tabTo(page, page.getByRole("button", { name: "Finish" }));
    await page.keyboard.press("Enter");

    await expect(page.getByRole("status").filter({ hasText: "Refreshed Vanishing gradients." })).toBeVisible();
    await expect(page.getByTestId("tutor-messages")).toBeVisible();
  });

  test("keyboard only: skip ends the offer and moves focus back to the panel", async ({ page, api }) => {
    await api.json("/concepts/*/refresh-offer", offer);

    await openAttention(page, api);
    await expect(page.getByTestId("refresh-offer")).toBeVisible();
    await tabTo(page, page.getByRole("button", { name: "Skip", exact: true }));
    await page.keyboard.press("Enter");

    await expect(page.getByTestId("refresh-offer")).toHaveCount(0);
    await expect(page.getByTestId("tutor-panel")).toBeFocused();
    await expect(page.getByTestId("tutor-messages").getByText("Hello")).toBeVisible();
  });
});

for (const scheme of ["light", "dark"] as const) {
  test(`the refresh offer and its review have no axe violations in ${scheme} mode`, async ({ page, api }) => {
    await page.addInitScript((value) => window.localStorage.setItem("synapse-theme", value), scheme);
    await api.json("/concepts/*/refresh-offer", offer);
    await api.json(`/concepts/${GRADIENTS}/refresh-review`, review);

    await openAttention(page, api);
    if (scheme === "dark") await expect(page.locator("html")).toHaveClass(/dark/);
    else await expect(page.locator("html")).not.toHaveClass(/dark/);

    await expect(page.getByTestId("refresh-offer")).toBeVisible();
    const axe = async () => {
      const results = await new AxeBuilder({ page }).include(TUTOR).analyze();
      expect(results.violations.map((v) => `${v.id}: ${v.help}`)).toEqual([]);
    };
    await axe();

    await page.getByRole("button", { name: "Refresh first" }).click();
    await expect(page.getByTestId("refresh-review")).toBeVisible();
    await axe();
  });
}

test.describe("on a narrow phone", () => {
  test.use({ viewport: { width: 360, height: 740 } });

  test("the offer fits the width and both choices can be tapped, then the review fits too", async ({ page, api }) => {
    await api.json("/concepts/*/refresh-offer", offer);
    await api.json(`/concepts/${GRADIENTS}/refresh-review`, review);
    const width = page.viewportSize()!.width;
    const sideways = () =>
      page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
    const inside = async (locator: Locator) => {
      const box = await locator.boundingBox();
      expect(box).not.toBeNull();
      expect(box!.x).toBeGreaterThanOrEqual(0);
      expect(box!.x + box!.width).toBeLessThanOrEqual(width);
    };

    await openAttention(page, api);
    const card = page.getByTestId("refresh-offer");
    await expect(card).toBeVisible();
    expect(await sideways()).toBeLessThanOrEqual(0);
    await inside(card);
    await expect(card.getByRole("button", { name: "Refresh first" })).toBeVisible();
    await expect(card.getByRole("button", { name: "Skip", exact: true })).toBeVisible();

    await card.getByRole("button", { name: "Refresh first" }).click();
    await expect(page.getByTestId("refresh-review")).toBeVisible();
    expect(await sideways()).toBeLessThanOrEqual(0);
    await inside(page.getByTestId("refresh-review"));
  });
});
