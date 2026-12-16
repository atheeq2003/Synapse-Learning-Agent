import AxeBuilder from "@axe-core/playwright";
import { type Locator, type Page } from "@playwright/test";

import { type Api, cors, expect, test } from "./fixtures";

// The home page with the API stubbed: the first visit, the next-step cards and the graph, the
// one-click actions, the failure states, keyboard use and the narrow layout.

const TOPIC_A = "11111111-1111-4111-8111-111111111111";
const TOPIC_B = "22222222-2222-4222-8222-222222222222";
const ATTENTION = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa";
const NEXT = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb";
const LIMITS = "cccccccc-cccc-4ccc-8ccc-cccccccccccc";

const FILLED = {
  due_reviews: 2,
  next_review_at: null,
  next_steps: [
    {
      kind: "review",
      action: "review",
      topic_id: null,
      concept_id: null,
      concept_name: null,
      state: null,
      count: 2,
    },
    {
      kind: "learn",
      action: "continue",
      topic_id: TOPIC_A,
      concept_id: ATTENTION,
      concept_name: "Attention",
      state: "learning",
      count: 0,
    },
    {
      kind: "learn",
      action: "start",
      topic_id: TOPIC_B,
      concept_id: LIMITS,
      concept_name: "Limits",
      state: "unknown",
      count: 0,
    },
  ],
  topics: [
    {
      topic_id: TOPIC_A,
      concept_id: ATTENTION,
      name: "Transformers",
      created_at: "2026-12-05T10:00:00Z",
      map_ready: true,
      counts: { learned: 1, fading: 0, learning: 1, unknown: 1, total: 3 },
    },
    {
      topic_id: TOPIC_B,
      concept_id: LIMITS,
      name: "Calculus",
      created_at: "2026-12-04T10:00:00Z",
      map_ready: true,
      counts: { learned: 1, fading: 0, learning: 0, unknown: 1, total: 2 },
    },
  ],
  graph: [
    {
      topic_id: TOPIC_A,
      name: "Transformers",
      concepts: [
        {
          concept_id: ATTENTION,
          name: "Attention",
          state: "learning",
          score: 0.42,
        },
        {
          concept_id: NEXT,
          name: "Self-attention",
          state: "unknown",
          score: null,
        },
        {
          concept_id: "dddddddd-dddd-4ddd-8ddd-dddddddddddd",
          name: "Tokens",
          state: "learned",
          score: 0.91,
        },
      ],
    },
    {
      topic_id: TOPIC_B,
      name: "Calculus",
      concepts: [
        { concept_id: LIMITS, name: "Limits", state: "unknown", score: null },
        {
          concept_id: "eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeee",
          name: "Derivatives",
          state: "learned",
          score: 0.9,
        },
      ],
    },
  ],
  pending_grades: [
    {
      id: "ffffffff-ffff-4fff-8fff-ffffffffffff",
      concept_id: NEXT,
      concept_name: "Self-attention",
      topic_id: TOPIC_A,
      created_at: "2026-12-10T10:00:00Z",
    },
  ],
  guided: [],
};

const EMPTY = {
  due_reviews: 0,
  next_review_at: null,
  next_steps: [],
  topics: [],
  graph: [],
  pending_grades: [],
  guided: [],
};

const NO_REVIEWS = {
  due_total: 0,
  items: [],
  left_out: 0,
  cap: 20,
  grading_available: true,
  grading_resets_on: null,
  next_due_at: null,
};

const NEW_TOPIC = {
  topic_id: "33333333-3333-4333-8333-333333333333",
  status: "needs_sense",
  concept_id: null,
  name: null,
  senses: [
    { index: 0, name: "Linear algebra", description: "Vectors and matrices." },
    { index: 1, name: "Linear algebra (history)", description: "Its history." },
  ],
  map_status: null,
};

const PROBLEM = (status: number, code: string) => ({
  code,
  title: code,
  status,
});

/** Answers the new-topic request and records the body it was sent. */
async function stubNewTopic(api: Api): Promise<{ body: unknown }> {
  const sent: { body: unknown } = { body: null };
  await api.route("/topics", (route) => {
    if (route.request().method() !== "POST") return route.fallback();
    sent.body = route.request().postDataJSON();
    return route.fulfill({ json: NEW_TOPIC, headers: cors(route) });
  });
  return sent;
}

/** Presses Tab until `target` has keyboard focus. Fails if it never gets it. */
async function tabTo(page: Page, target: Locator) {
  for (let presses = 0; presses < 60; presses += 1) {
    if (await target.evaluate((el) => el === document.activeElement)) return;
    await page.keyboard.press("Tab");
  }
  throw new Error("the element never received keyboard focus");
}

/** The failure message on the page. The route announcer is also an empty alert, so skip it. */
function failure(page: Page): Locator {
  return page.getByRole("alert").filter({ hasText: /\S/ });
}

async function expectNoAxeViolations(page: Page) {
  const results = await new AxeBuilder({ page })
    .exclude(".react-flow")
    .withTags(["wcag2a", "wcag2aa"])
    .analyze();
  expect(results.violations).toEqual([]);
}

test("a first visit asks what to learn, offers three examples and draws no graph", async ({
  page,
  api,
}) => {
  await api.json("/dashboard", EMPTY);
  await page.goto("/");

  await expect(
    page.getByRole("heading", { name: "What do you want to learn?" }),
  ).toBeVisible();
  await expect(page.getByLabel("Topic", { exact: true })).toBeVisible();
  for (const name of ["Transformers", "Linear algebra", "Rust ownership"]) {
    await expect(page.getByRole("button", { name })).toBeVisible();
  }
  await expect(
    page.getByRole("heading", { name: "Knowledge graph" }),
  ).toHaveCount(0);
  await expect(page.getByTestId("concept-node")).toHaveCount(0);
});

test("an example starts a map in one click: the dialog looks the topic up at once", async ({
  page,
  api,
}) => {
  await api.json("/dashboard", EMPTY);
  const sent = await stubNewTopic(api);
  await page.goto("/");

  await page.getByRole("button", { name: "Linear algebra" }).click();
  await expect(page.getByRole("dialog")).toBeVisible();
  await expect(page.getByRole("dialog")).toContainText("Vectors and matrices.");
  expect(sent.body).toEqual({ text: "Linear algebra" });
});

test("the topic field starts a map with Enter, and Start stays off until something is typed", async ({
  page,
  api,
}) => {
  await api.json("/dashboard", EMPTY);
  const sent = await stubNewTopic(api);
  await page.goto("/");

  const field = page.getByLabel("Topic", { exact: true });
  const start = page.getByRole("button", { name: "Start" });
  await expect(start).toBeDisabled();
  await field.fill("   ");
  await expect(start).toBeDisabled();

  await field.fill("Linear algebra");
  await expect(start).toBeEnabled();
  await field.press("Enter");
  await expect(page.getByRole("dialog")).toContainText("Vectors and matrices.");
  expect(sent.body).toEqual({ text: "Linear algebra" });
});

test("with a pending grade but no topics, the dashboard shows instead of the first visit", async ({
  page,
  api,
}) => {
  await api.json("/dashboard", {
    ...EMPTY,
    pending_grades: FILLED.pending_grades,
  });
  await page.goto("/");

  await expect(page.getByRole("heading", { name: "Dashboard" })).toBeVisible();
  await expect(page.getByText("Grade pending")).toBeVisible();
  await expect(
    page.getByRole("heading", { name: "What do you want to learn?" }),
  ).toHaveCount(0);
});

test("with topics but nothing due or next, the steps say so and the graph still shows", async ({
  page,
  api,
}) => {
  await api.json("/dashboard", {
    ...FILLED,
    due_reviews: 0,
    next_review_at: "2026-12-14T08:00:00Z",
    next_steps: [],
    pending_grades: [],
    guided: [],
  });
  await page.setViewportSize({ width: 1280, height: 900 });
  await page.goto("/");

  await expect(page.getByText("Nothing to study right now.")).toBeVisible();
  await expect(page.getByRole("link", { name: /^Review \d/ })).toHaveCount(0);
  await expect(page.getByTestId("concept-node")).toHaveCount(5);
});

test("the dashboard lists the next steps, the pending grade and each topic's progress", async ({
  page,
  api,
}) => {
  await api.json("/dashboard", FILLED);
  await page.goto("/");

  await expect(page.getByRole("heading", { name: "Dashboard" })).toBeVisible();
  await expect(page.getByRole("link", { name: "Review 2" })).toHaveAttribute(
    "href",
    "/review",
  );
  await expect(page.getByRole("link", { name: "Continue" })).toHaveAttribute(
    "href",
    `/topics/${TOPIC_A}?concept=${ATTENTION}`,
  );
  await expect(page.getByRole("link", { name: "Start" })).toHaveAttribute(
    "href",
    `/topics/${TOPIC_B}?concept=${LIMITS}`,
  );
  await expect(page.getByText("Grade pending")).toBeVisible();
  await expect(
    page.getByRole("img", {
      name: "Learned 1, Fading 0, Learning 1, Unknown 1",
    }),
  ).toBeVisible();
});

test("a pending grade leaves the list once it is graded", async ({
  page,
  api,
}) => {
  await api.json("/dashboard", FILLED);
  await page.goto("/");
  await expect(page.getByText("Grade pending")).toBeVisible();

  await api.json("/dashboard", { ...FILLED, pending_grades: [] });
  await page.reload();
  await expect(page.getByRole("heading", { name: "Next steps" })).toBeVisible();
  await expect(page.getByText("Grade pending")).toHaveCount(0);
  await expect(
    page.getByRole("heading", { name: "Waiting for grades" }),
  ).toHaveCount(0);
});

test("Review 2 opens the review session in one click", async ({
  page,
  api,
}) => {
  await api.json("/dashboard", FILLED);
  await api.json("/reviews", NO_REVIEWS);
  await page.goto("/");

  await page.getByRole("link", { name: "Review 2" }).click();
  await expect(page).toHaveURL(/\/review$/);
});

test("Continue opens the concept's thread on its topic in one click", async ({
  page,
  api,
}) => {
  await api.json("/dashboard", FILLED);
  await page.goto("/");

  await page.getByRole("link", { name: "Continue" }).click();
  await expect(page).toHaveURL(
    new RegExp(`/topics/${TOPIC_A}\\?concept=${ATTENTION}$`),
  );
});

test("Start opens the next concept of a topic that has not begun, in one click", async ({
  page,
  api,
}) => {
  await api.json("/dashboard", FILLED);
  await page.goto("/");

  await page.getByRole("link", { name: "Start" }).click();
  await expect(page).toHaveURL(
    new RegExp(`/topics/${TOPIC_B}\\?concept=${LIMITS}$`),
  );
});

test("a pending grade's Open link opens its concept", async ({ page, api }) => {
  await api.json("/dashboard", FILLED);
  await page.setViewportSize({ width: 1280, height: 900 });
  await page.goto("/");

  await page.getByRole("link", { name: "Open", exact: true }).click();
  await expect(page).toHaveURL(
    new RegExp(`/topics/${TOPIC_A}\\?concept=${NEXT}$`),
  );
});

test("a topic's progress bar opens its map on click", async ({ page, api }) => {
  await api.json("/dashboard", FILLED);
  await page.setViewportSize({ width: 1280, height: 900 });
  await page.goto("/");

  await page.getByRole("link", { name: /^Calculus/ }).click();
  await expect(page).toHaveURL(new RegExp(`/topics/${TOPIC_B}$`));
});

test("the graph draws every concept, clustered by topic, at a tablet or desktop width", async ({
  page,
  api,
}) => {
  await api.json("/dashboard", FILLED);
  await page.setViewportSize({ width: 1280, height: 900 });
  await page.goto("/");

  await expect(
    page.getByRole("heading", { name: "Knowledge graph" }),
  ).toBeVisible();
  await expect(
    page.getByRole("heading", { name: "Transformers" }),
  ).toBeVisible();
  await expect(page.getByRole("heading", { name: "Calculus" })).toBeVisible();
  await expect(page.getByTestId("concept-node")).toHaveCount(5);
  await expect(page.getByRole("button", { name: "Open graph" })).toBeHidden();
  // Two columns: the graph sits to the right of the next steps.
  const next = await page
    .getByRole("heading", { name: "Next steps" })
    .boundingBox();
  const graph = await page
    .getByRole("heading", { name: "Knowledge graph" })
    .boundingBox();
  expect(next && graph && graph.x > next.x + 200).toBe(true);
});

test("clicking a graph node opens that concept; its score opens the explainer", async ({
  page,
  api,
}) => {
  await api.json("/dashboard", FILLED);
  await page.setViewportSize({ width: 1280, height: 900 });
  await page.goto("/");

  await page.getByRole("group", { name: /^Limits,/ }).click();
  await expect(page).toHaveURL(
    new RegExp(`/topics/${TOPIC_B}\\?concept=${LIMITS}$`),
  );

  await page.goto("/");
  const attention = page.getByRole("group", { name: /^Attention,/ });
  await attention.hover();
  await page
    .getByRole("button", { name: "Why this score? Attention, 0.42" })
    .click();
  await expect(page).toHaveURL(
    new RegExp(`/topics/${TOPIC_A}\\?concept=${ATTENTION}&explain=1$`),
  );
});

test("Tab reaches Review 2 and Enter opens the review session", async ({
  page,
  api,
}) => {
  await api.json("/dashboard", FILLED);
  await api.json("/reviews", NO_REVIEWS);
  await page.goto("/");

  await tabTo(page, page.getByRole("link", { name: "Review 2" }));
  await page.keyboard.press("Enter");
  await expect(page).toHaveURL(/\/review$/);
});

test("a graph node takes keyboard focus and Enter opens its concept", async ({
  page,
  api,
}) => {
  await api.json("/dashboard", FILLED);
  await page.setViewportSize({ width: 1280, height: 900 });
  await page.goto("/");

  await tabTo(page, page.locator(`.react-flow__node[data-id="${LIMITS}"]`));
  await page.keyboard.press("Enter");
  await expect(page).toHaveURL(
    new RegExp(`/topics/${TOPIC_B}\\?concept=${LIMITS}$`),
  );
});

test("Tab reaches a score button and Enter opens the score explainer", async ({
  page,
  api,
}) => {
  await api.json("/dashboard", FILLED);
  await page.setViewportSize({ width: 1280, height: 900 });
  await page.goto("/");

  await tabTo(
    page,
    page.getByRole("button", { name: "Why this score? Attention, 0.42" }),
  );
  await page.keyboard.press("Enter");
  await expect(page).toHaveURL(
    new RegExp(`/topics/${TOPIC_A}\\?concept=${ATTENTION}&explain=1$`),
  );
});

test("the first-visit example buttons are reachable by Tab", async ({
  page,
  api,
}) => {
  await api.json("/dashboard", EMPTY);
  await page.goto("/");

  await tabTo(page, page.getByRole("button", { name: "Rust ownership" }));
  await expect(
    page.getByRole("button", { name: "Rust ownership" }),
  ).toBeFocused();
});

test("a failed load shows the message and Try again loads the dashboard", async ({
  page,
  api,
}) => {
  let calls = 0;
  await api.route("/dashboard", (route) => {
    if (route.request().method() !== "GET") return route.fallback();
    calls += 1;
    if (calls === 1) {
      return route.fulfill({
        status: 500,
        contentType: "application/problem+json",
        headers: cors(route),
        body: JSON.stringify(PROBLEM(500, "internal")),
      });
    }
    return route.fulfill({ json: FILLED, headers: cors(route) });
  });
  await page.goto("/");

  await expect(failure(page)).toHaveText("Something went wrong. Try again.");
  await expect(page.getByRole("heading", { name: "Next steps" })).toHaveCount(
    0,
  );
  await page.getByRole("button", { name: "Try again" }).click();
  await expect(page.getByRole("heading", { name: "Next steps" })).toBeVisible();
  expect(calls).toBe(2);
});

test("a rate-limited load says when to try again and Try again works after the wait", async ({
  page,
  api,
}) => {
  let calls = 0;
  await api.route("/dashboard", (route) => {
    if (route.request().method() !== "GET") return route.fallback();
    calls += 1;
    if (calls === 1) {
      return route.fulfill({
        status: 429,
        contentType: "application/problem+json",
        headers: cors(route, { "retry-after": "90" }),
        body: JSON.stringify(PROBLEM(429, "rate_limited")),
      });
    }
    return route.fulfill({ json: FILLED, headers: cors(route) });
  });
  await page.goto("/");

  await expect(failure(page)).toHaveText(
    "Too many attempts. Try again in 2 minutes.",
  );
  await page.getByRole("button", { name: "Try again" }).click();
  await expect(page.getByRole("heading", { name: "Next steps" })).toBeVisible();
});

test("a missing dashboard shows the generic failure and keeps Try again", async ({
  page,
  api,
}) => {
  await api.json("/dashboard", PROBLEM(404, "not_found"), 404);
  await page.goto("/");

  await expect(failure(page)).toHaveText("Something went wrong. Try again.");
  await expect(page.getByRole("button", { name: "Try again" })).toBeVisible();
  await expect(
    page.getByRole("heading", { name: "What do you want to learn?" }),
  ).toHaveCount(0);
});

test("on a phone the graph is replaced by progress bars and an Open graph link", async ({
  page,
  api,
}) => {
  await api.json("/dashboard", FILLED);
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto("/");

  await expect(
    page.getByRole("heading", { name: "Your topics" }),
  ).toBeVisible();
  await expect(
    page.getByRole("img", {
      name: "Learned 1, Fading 0, Learning 1, Unknown 1",
    }),
  ).toBeVisible();
  await expect(
    page.getByRole("heading", { name: "Knowledge graph" }),
  ).toBeHidden();

  await page.getByRole("button", { name: "Open graph" }).click();
  await expect(
    page.getByRole("heading", { name: "Knowledge graph" }),
  ).toBeVisible();
});

test("the phone layout fits the screen width and its cards stay on screen", async ({
  page,
  api,
}) => {
  await api.json("/dashboard", FILLED);
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto("/");
  await expect(page.getByRole("heading", { name: "Next steps" })).toBeVisible();

  const overflow = await page.evaluate(
    () => document.documentElement.scrollWidth - window.innerWidth,
  );
  expect(overflow).toBeLessThanOrEqual(0);
  const review = await page
    .getByRole("link", { name: "Review 2" })
    .boundingBox();
  expect(review && review.x >= 0 && review.x + review.width <= 390).toBe(true);
});

test("the graph switches to the side-by-side layout at 768 px, not before", async ({
  page,
  api,
}) => {
  await api.json("/dashboard", FILLED);
  await page.setViewportSize({ width: 767, height: 900 });
  await page.goto("/");
  await expect(page.getByRole("button", { name: "Open graph" })).toBeVisible();
  await expect(
    page.getByRole("heading", { name: "Knowledge graph" }),
  ).toBeHidden();

  await page.setViewportSize({ width: 768, height: 900 });
  await expect(
    page.getByRole("heading", { name: "Knowledge graph" }),
  ).toBeVisible();
  await expect(page.getByRole("button", { name: "Open graph" })).toBeHidden();
});

test("on a phone, Tab reaches Open graph and Enter shows the graph", async ({
  page,
  api,
}) => {
  await api.json("/dashboard", FILLED);
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto("/");

  const open = page.getByRole("button", { name: "Open graph" });
  await tabTo(page, open);
  await page.keyboard.press("Enter");
  await expect(
    page.getByRole("heading", { name: "Knowledge graph" }),
  ).toBeVisible();
  await expect(open).toHaveAttribute("aria-expanded", "true");
});

for (const theme of ["light", "dark"] as const) {
  test(`the dashboard has no accessibility violations in ${theme} mode`, async ({
    page,
    api,
  }) => {
    await page.addInitScript(
      (value) => window.localStorage.setItem("synapse-theme", value),
      theme,
    );
    await api.json("/dashboard", FILLED);
    await page.goto("/");
    await expect(
      page.getByRole("heading", { name: "Next steps" }),
    ).toBeVisible();
    if (theme === "dark")
      await expect(page.locator("html")).toHaveClass(/dark/);
    else await expect(page.locator("html")).not.toHaveClass(/dark/);

    await expectNoAxeViolations(page);
  });

  test(`the first visit has no accessibility violations in ${theme} mode`, async ({
    page,
    api,
  }) => {
    await page.addInitScript(
      (value) => window.localStorage.setItem("synapse-theme", value),
      theme,
    );
    await api.json("/dashboard", EMPTY);
    await page.goto("/");
    await expect(
      page.getByRole("heading", { name: "What do you want to learn?" }),
    ).toBeVisible();

    await expectNoAxeViolations(page);
  });
}

test("the phone layout has no accessibility violations", async ({
  page,
  api,
}) => {
  await api.json("/dashboard", FILLED);
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto("/");
  await expect(page.getByRole("heading", { name: "Next steps" })).toBeVisible();

  await expectNoAxeViolations(page);
});
