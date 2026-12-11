import AxeBuilder from "@axe-core/playwright";

import { type Api, cors, expect, test } from "./fixtures";

// `/review` with the API stubbed: the session's order and words, a graded answer that moves a
// state, the summary, the no-model note and the rail badge. The API picks, grades and schedules;
// the page only shows what it says.

const CONCEPT_A = "aaaaaaa1-0000-4000-8000-000000000001";
const CONCEPT_B = "aaaaaaa2-0000-4000-8000-000000000002";
const NEXT_DUE = "2026-12-15T10:00:00Z";

const item = (
  concept: string,
  name: string,
  question: string,
  kind: "mcq" | "free_text" = "mcq",
) => ({
  concept_id: concept,
  concept_name: name,
  topic_name: "Deep learning",
  last_reviewed_days_ago: 12,
  start_state: "fading",
  question: {
    id: question,
    level: "apply",
    kind,
    stem: `About ${name}?`,
    options: kind === "mcq" ? ["Loss", "Gradient", "Batch"] : [],
  },
});

function session(over: Record<string, unknown> = {}) {
  return {
    due_total: 2,
    items: [
      item(
        CONCEPT_A,
        "Vanishing gradients",
        "10000000-0000-4000-8000-000000000001",
      ),
      item(
        CONCEPT_B,
        "Backpropagation",
        "10000000-0000-4000-8000-000000000002",
      ),
    ],
    left_out: 0,
    cap: 20,
    grading_available: true,
    grading_resets_on: null,
    next_due_at: null,
    ...over,
  };
}

/** Grades every answer as `learned` and passes the first; the state change is the API's to say. */
async function stubAnswers(api: Api, seen: string[]) {
  await api.route("/reviews/*/questions/*/answer", (route) => {
    if (route.request().method() !== "POST") return route.fallback();
    const body = route.request().postDataJSON() as { selected_index: number };
    const concept = new URL(route.request().url()).pathname.split("/")[3];
    seen.push(`${concept}:${body.selected_index}`);
    return route.fulfill({
      json: {
        answer_id: `bbbbbbbb-0000-4000-8000-00000000000${seen.length}`,
        status: "graded",
        passed: body.selected_index === 1,
        state: "learned",
      },
      headers: cors(route),
    });
  });
}

test("a session walks through the due reviews and ends with the state changes and the next day", async ({
  page,
  api,
}) => {
  await api.json("/reviews", session());
  await api.json("/reviews/summary", { due: 0, next_due_at: NEXT_DUE });
  const seen: string[] = [];
  await stubAnswers(api, seen);

  await page.goto("/review");
  await expect(page.getByText("2 reviews due.")).toBeVisible();
  const first = page.getByRole("group", {
    name: "Review of Vanishing gradients",
  });
  await expect(first).toContainText(
    "Deep learning · Last reviewed 12 days ago",
  );
  await expect(first).toContainText("1 of 2");

  const results = await new AxeBuilder({ page }).analyze();
  expect(results.violations.map((v) => `${v.id}: ${v.help}`)).toEqual([]);

  // Number key, Sure, Enter submits; Enter then goes to the next review. "2" is the right option.
  await page.keyboard.press("2");
  await page.keyboard.press("s");
  await page.keyboard.press("Enter");
  await expect(page.getByTestId("check-result")).toHaveText("Correct.");
  await page.keyboard.press("Enter");

  await expect(
    page.getByRole("group", { name: "Review of Backpropagation" }),
  ).toContainText("2 of 2");
  await page.keyboard.press("1");
  await page.keyboard.press("g");
  await page.keyboard.press("Enter");
  await expect(page.getByTestId("check-result")).toHaveText("Not quite.");
  await page.keyboard.press("Enter");

  await expect(page.getByTestId("review-count")).toHaveText("2 reviewed");
  await expect(
    page.getByRole("list", { name: "State changes" }).getByRole("listitem"),
  ).toHaveText([
    "Vanishing gradients: Fading → Learned",
    "Backpropagation: Fading → Learned",
  ]);
  await expect(page.getByText(/^Next review \w+\.$/)).toBeVisible();
  await expect(
    page.getByRole("link", { name: "Back to dashboard" }),
  ).toBeVisible();
  expect(seen).toEqual([`${CONCEPT_A}:1`, `${CONCEPT_B}:0`]);
});

test("with no model only multiple-choice questions are served, and the reset day is named", async ({
  page,
  api,
}) => {
  await api.json(
    "/reviews",
    session({
      due_total: 1,
      items: [
        item(
          CONCEPT_A,
          "Vanishing gradients",
          "10000000-0000-4000-8000-000000000001",
        ),
      ],
      grading_available: false,
      grading_resets_on: "2027-01-01",
    }),
  );
  await api.json("/reviews/summary", { due: 1, next_due_at: null });

  await page.goto("/review");
  await expect(page.getByRole("note")).toContainText(
    "Written answers come back when your budget resets on",
  );
  await expect(page.getByRole("radio", { name: /Gradient/ })).toBeVisible();
  await expect(page.getByRole("textbox", { name: "Your answer" })).toHaveCount(
    0,
  );
});

test("with nothing due the page says when the next review is, and the rail badge is hidden", async ({
  page,
  api,
}) => {
  await api.json(
    "/reviews",
    session({ due_total: 0, items: [], next_due_at: NEXT_DUE }),
  );
  await api.json("/reviews/summary", { due: 0, next_due_at: NEXT_DUE });

  await page.goto("/review");
  await expect(page.getByTestId("review-empty")).toHaveText(
    /^Nothing due\. Next review \w+\.$/,
  );
  await expect(page.getByTestId("review-badge")).toHaveCount(0);
});

test("the rail badge shows how many reviews are due", async ({ page, api }) => {
  await api.json("/reviews", session({ due_total: 3 }));
  await api.json("/reviews/summary", { due: 3, next_due_at: null });

  await page.goto("/review");
  await expect(page.getByTestId("review-badge").first()).toHaveText("3");
});

// The cap, the left-out reviews, the failures, the keyboard, both colour schemes and a phone width.

/** Twenty due reviews, the most overdue first (40 days down to 21), to show the cap. */
const CAPPED = Array.from({ length: 20 }, (_, n) => {
  const digits = String(n + 1).padStart(12, "0");
  return {
    ...item(
      `aaaaaaa0-0000-4000-8000-${digits}`,
      `Concept ${n + 1}`,
      `10000000-0000-4000-8000-${digits}`,
    ),
    last_reviewed_days_ago: 40 - n,
  };
});

test("a backlog bigger than the cap says so and serves the 20 most overdue, in order", async ({
  page,
  api,
}) => {
  await api.json(
    "/reviews",
    session({ due_total: 47, items: CAPPED, left_out: 0 }),
  );
  await api.json("/reviews/summary", { due: 47, next_due_at: null });

  await page.goto("/review");
  await expect(
    page.getByText("47 due. This session covers the 20 most overdue."),
  ).toBeVisible();
  const first = page.getByRole("group", { name: "Review of Concept 1" });
  await expect(first).toContainText("Last reviewed 40 days ago");
  await expect(first).toContainText("1 of 20");
});

test("reviews with no checked question are left out and the summary says how many are ready later", async ({
  page,
  api,
}) => {
  await api.json(
    "/reviews",
    session({ due_total: 2, items: [session().items[0]], left_out: 1 }),
  );
  await api.json("/reviews/summary", { due: 1, next_due_at: NEXT_DUE });
  const seen: string[] = [];
  await stubAnswers(api, seen);

  await page.goto("/review");
  await expect(
    page.getByRole("group", { name: "Review of Vanishing gradients" }),
  ).toBeVisible();
  await page.keyboard.press("1");
  await page.keyboard.press("s");
  await page.keyboard.press("Enter");
  // Wait for the grade before moving on: a second Enter sent while grading is in flight is lost.
  await expect(page.getByTestId("check-result")).toHaveText("Not quite.");
  await page.keyboard.press("Enter");

  await expect(page.getByTestId("review-count")).toHaveText("1 reviewed");
  await expect(page.getByText("1 review will be ready later.")).toBeVisible();
  await expect(page.getByText(/^Next review \w+\.$/)).toBeVisible();
});

test("when every due review is left out the page says so and serves nothing", async ({
  page,
  api,
}) => {
  await api.json("/reviews", session({ due_total: 2, items: [], left_out: 2 }));
  await api.json("/reviews/summary", { due: 2, next_due_at: null });

  await page.goto("/review");
  await expect(page.getByText("2 reviews due.")).toBeVisible();
  await expect(page.getByText("2 reviews will be ready later.")).toBeVisible();
  await expect(page.getByTestId("check-card")).toHaveCount(0);
  await expect(
    page.getByRole("link", { name: "Back to dashboard" }),
  ).toBeVisible();
});

test("when the session cannot load the learner sees a retry message and no review", async ({
  page,
  api,
}) => {
  await api.json(
    "/reviews",
    { code: "internal", title: "Internal error", status: 500 },
    500,
  );

  await page.goto("/review");
  await expect(
    page.getByText("Reviews could not be loaded. Try again in a moment."),
  ).toBeVisible();
  await expect(page.getByTestId("check-card")).toHaveCount(0);
});

test("a refused answer (429) keeps the review on screen and the toast names the wait", async ({
  page,
  api,
}) => {
  await api.json("/reviews", session());
  await api.route("/reviews/*/questions/*/answer", (route) => {
    if (route.request().method() !== "POST") return route.fallback();
    return route.fulfill({
      status: 429,
      json: { code: "rate_limited", title: "Too many requests", status: 429 },
      headers: cors(route, { "Retry-After": "30" }),
    });
  });

  await page.goto("/review");
  await expect(
    page.getByRole("group", { name: "Review of Vanishing gradients" }),
  ).toBeFocused();
  await page.keyboard.press("1");
  await page.keyboard.press("s");
  await page.keyboard.press("Enter");

  await expect(page.getByTestId("check-result")).toHaveText(
    "That did not go through. Try again.",
  );
  await expect(
    page.getByText("Too many requests. Try again in 30 s."),
  ).toBeVisible();
  await expect(
    page.getByRole("group", { name: "Review of Vanishing gradients" }),
  ).toContainText("1 of 2");
});

for (const failure of [
  { status: 500, code: "internal", title: "Internal error" },
  { status: 404, code: "not_found", title: "Not found" },
]) {
  test(`a failed answer (${failure.status}) keeps the review on screen so it can be answered again`, async ({
    page,
    api,
  }) => {
    await api.json("/reviews", session());
    await api.route("/reviews/*/questions/*/answer", (route) => {
      if (route.request().method() !== "POST") return route.fallback();
      return route.fulfill({
        status: failure.status,
        json: failure,
        headers: cors(route),
      });
    });

    await page.goto("/review");
    await expect(
      page.getByRole("group", { name: "Review of Vanishing gradients" }),
    ).toBeFocused();
    await page.keyboard.press("1");
    await page.keyboard.press("s");
    await page.keyboard.press("Enter");

    await expect(page.getByTestId("check-result")).toHaveText(
      "That did not go through. Try again.",
    );
    await expect(page.getByText("About Vanishing gradients?")).toBeVisible();
    await expect(page.getByRole("button", { name: "Submit" })).toBeEnabled();
  });
}

test("the session can be run from the keyboard alone and focus follows the card", async ({
  page,
  api,
}) => {
  await api.json("/reviews", session());
  await api.json("/reviews/summary", { due: 0, next_due_at: NEXT_DUE });
  const seen: string[] = [];
  await stubAnswers(api, seen);

  await page.goto("/review");
  const card = page.getByRole("group", {
    name: "Review of Vanishing gradients",
  });
  await expect(card).toBeFocused();
  await page.keyboard.press("2");
  await page.keyboard.press("g");
  await page.keyboard.press("Enter");
  await expect(page.getByTestId("check-next")).toBeFocused();
  await page.keyboard.press("Enter");

  await expect(
    page.getByRole("group", { name: "Review of Backpropagation" }),
  ).toBeFocused();
  await page.keyboard.press("1");
  await page.keyboard.press("s");
  await page.keyboard.press("Enter");
  await expect(page.getByTestId("check-result")).toHaveText("Not quite.");
  await page.keyboard.press("Enter");

  await expect(page.getByTestId("review-count")).toHaveText("2 reviewed");
  await expect(
    page.getByRole("link", { name: "Back to dashboard" }),
  ).toBeVisible();
  expect(seen).toEqual([`${CONCEPT_A}:1`, `${CONCEPT_B}:0`]);
});

for (const scheme of ["light", "dark"] as const) {
  test(`the session and its summary have no accessibility violations in ${scheme} mode`, async ({
    page,
    api,
  }) => {
    await page.emulateMedia({ colorScheme: scheme });
    await api.json("/reviews", session());
    await api.json("/reviews/summary", { due: 0, next_due_at: NEXT_DUE });
    await stubAnswers(api, []);

    await page.goto("/review");
    await expect(page.locator("html")).toHaveClass(
      scheme === "dark" ? /dark/ : /^(?!.*\bdark\b)/,
    );
    const onCard = await new AxeBuilder({ page }).analyze();
    expect(onCard.violations.map((v) => `${v.id}: ${v.help}`)).toEqual([]);

    await expect(
      page.getByRole("group", { name: "Review of Vanishing gradients" }),
    ).toBeFocused();
    await page.keyboard.press("2");
    await page.keyboard.press("s");
    await page.keyboard.press("Enter");
    await expect(page.getByTestId("check-result")).toHaveText("Correct.");
    await page.keyboard.press("Enter");
    await expect(
      page.getByRole("group", { name: "Review of Backpropagation" }),
    ).toBeFocused();
    await page.keyboard.press("1");
    await page.keyboard.press("s");
    await page.keyboard.press("Enter");
    await expect(page.getByTestId("check-result")).toHaveText("Not quite.");
    await page.keyboard.press("Enter");
    await expect(page.getByTestId("review-count")).toHaveText("2 reviewed");

    const onSummary = await new AxeBuilder({ page }).analyze();
    expect(onSummary.violations.map((v) => `${v.id}: ${v.help}`)).toEqual([]);
  });
}

test.describe("on a narrow phone", () => {
  test.use({ viewport: { width: 360, height: 740 } });

  test("the session and its summary fit the width with no sideways scroll", async ({
    page,
    api,
  }) => {
    await api.json("/reviews", session());
    await api.json("/reviews/summary", { due: 0, next_due_at: NEXT_DUE });
    await stubAnswers(api, []);

    await page.goto("/review");
    const card = page.getByTestId("check-card");
    await expect(card).toBeVisible();
    const width = page.viewportSize()!.width;
    expect(
      await page.evaluate(
        () => document.documentElement.scrollWidth - window.innerWidth,
      ),
    ).toBeLessThanOrEqual(0);
    const box = await card.boundingBox();
    expect(box && box.x >= 0 && box.x + box.width <= width).toBe(true);

    await expect(card).toBeFocused();
    await page.keyboard.press("2");
    await page.keyboard.press("s");
    await page.keyboard.press("Enter");
    await expect(page.getByTestId("check-result")).toHaveText("Correct.");
    await page.keyboard.press("Enter");
    await expect(
      page.getByRole("group", { name: "Review of Backpropagation" }),
    ).toBeFocused();
    await page.keyboard.press("1");
    await page.keyboard.press("s");
    await page.keyboard.press("Enter");
    await expect(page.getByTestId("check-result")).toHaveText("Not quite.");
    await page.keyboard.press("Enter");
    await expect(page.getByTestId("review-count")).toHaveText("2 reviewed");
    expect(
      await page.evaluate(
        () => document.documentElement.scrollWidth - window.innerWidth,
      ),
    ).toBeLessThanOrEqual(0);
  });
});
