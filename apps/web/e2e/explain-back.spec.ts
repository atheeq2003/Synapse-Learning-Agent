import AxeBuilder from "@axe-core/playwright";
import type { Locator, Page, Route } from "@playwright/test";

import { type Api, cors, expect, test } from "./fixtures";

// "Explain it back" in the concept panel, with the API stubbed: the textarea, the refusals, the
// checklist and "Ask the tutor about this" are under test, not the grader. The API decides every
// state; the page shows what it sent and no score.

const TOPIC = "11111111-1111-4111-8111-111111111111";
const STREAM = `**/v1/topics/${TOPIC}/map/stream`;
const LOOPS = "33333333-3333-4333-8333-333333333333";
const EXPLAIN = "Explain Loops in your own words, as if to a colleague.";
const GOOD =
  "A loop repeats a block while a condition holds, so the work is done once per pass.";

type Loops = "learning" | "learned";

function frames(loops: Loops) {
  return [
    {
      id: "1-0",
      event: {
        type: "map.node",
        ref: "root",
        name: "Python",
        description: "About it",
        depth: 0,
      },
    },
    {
      id: "2-0",
      event: {
        type: "map.node",
        ref: "loops",
        name: "Loops",
        description: "About loops",
        depth: 1,
      },
    },
    {
      id: "3-0",
      event: {
        type: "map.edge",
        src: "loops",
        dst: "root",
        edge_type: "prerequisite_of",
      },
    },
    {
      id: "4-0",
      event: {
        type: "map.states",
        nodes: [
          {
            ref: "root",
            concept_id: "55555555-5555-4555-8555-555555555555",
            state: "unknown",
            visible: true,
            revealable: false,
          },
          {
            ref: "loops",
            concept_id: LOOPS,
            state: loops,
            visible: true,
            revealable: false,
          },
        ],
        known_hidden: 0,
      },
    },
    { id: "5-0", event: { type: "map.path", order: ["loops"] } },
    {
      id: "6-0",
      event: {
        type: "map.done",
        base_map_id: "22222222-2222-4222-8222-222222222222",
        nodes: 2,
        edges: 1,
        dropped_edges: [],
      },
    },
  ];
}

/** The map as the learner sees it before a check; the stream is stubbed so the test controls Loops. */
function sse(route: Route, loops: Loops) {
  const lines = ["retry: 100", ""];
  for (const { id, event } of frames(loops)) {
    lines.push(
      `id: ${id}`,
      `event: ${event.type}`,
      `data: ${JSON.stringify({ v: 1, ...event })}`,
      "",
    );
  }
  return route.fulfill({
    status: 200,
    contentType: "text/event-stream",
    headers: cors(route, { "cache-control": "no-cache" }),
    body: `${lines.join("\n")}\n`,
  });
}

type Point = { result: "covered" | "missed" | "misconception"; text: string };

function feedback(points: Point[], recorded: Loops = "learning") {
  return {
    id: "e1e1e1e1-0000-4000-8000-000000000001",
    concept_id: LOOPS,
    points: points.map((point, index) => ({
      key_point_id: `kp_${index + 1}`,
      text: point.text,
      result: point.result,
      misconception_id:
        point.result === "misconception" ? "loops_run_once" : null,
    })),
    start_state: "learning",
    state: recorded,
    changed: recorded !== "learning",
  };
}

const POINTS = [
  {
    result: "covered" as const,
    text: "A loop repeats a block while a condition holds.",
  },
  {
    result: "missed" as const,
    text: "The condition is checked before every pass.",
  },
  {
    result: "misconception" as const,
    text: "A loop always runs at least once.",
  },
];

/** Stub the explain-back call; the count of requests is what the refusal tests check. */
async function stubExplain(
  page: Page,
  api: Api,
  answer: () => ReturnType<typeof feedback>,
) {
  const tally = { posts: 0, maps: 0 };
  const stored: { loops: Loops } = { loops: "learning" };
  await api.route("/concepts/*/explain-back", (route) => {
    if (route.request().method() !== "POST") return route.fallback();
    tally.posts += 1;
    const body = answer();
    stored.loops = body.state;
    return route.fulfill({ json: body, headers: cors(route) });
  });
  await page.route(STREAM, (route) => {
    tally.maps += 1;
    return sse(route, stored.loops);
  });
  return tally;
}

/** Stub the explain-back call to fail with one problem response. */
async function stubFailure(
  api: Api,
  status: number,
  body: Record<string, unknown>,
  headers: Record<string, string> = {},
) {
  await api.route("/concepts/*/explain-back", (route) => {
    if (route.request().method() !== "POST") return route.fallback();
    return route.fulfill({
      status,
      contentType: "application/problem+json",
      headers: cors(route, headers),
      body: JSON.stringify({ ...body, status }),
    });
  });
}

/**
 * Moves focus with the keyboard until `target` has it; the keyboard alone must reach every control.
 * Focus can start after the target (an opened tutor takes focus), so when Tab does not reach it,
 * Shift+Tab walks back to it.
 */
async function tabTo(page: Page, target: Locator) {
  for (const key of ["Tab", "Shift+Tab"] as const) {
    for (let press = 0; press < 40; press += 1) {
      if (await target.evaluate((el) => el === document.activeElement)) return;
      await page.keyboard.press(key);
    }
  }
  await expect(target).toBeFocused();
}

async function openLoops(page: Page) {
  await page.goto(`/topics/${TOPIC}`);
  await expect(page.getByTestId("map-live")).toHaveText("Map ready.");
  await page.locator(".react-flow__node-concept").first().focus();
  await page.keyboard.press("Enter");
  await expect(page.getByTestId("concept-panel")).toBeVisible();
  await page.getByRole("button", { name: "Explain it back" }).click();
  await expect(page.getByTestId("explain-back-panel")).toBeVisible();
}

test("the prompt names the concept and a count of words is shown as the learner types", async ({
  page,
  api,
}) => {
  await stubExplain(page, api, () => feedback(POINTS));
  await openLoops(page);
  await expect(page.getByLabel(EXPLAIN)).toBeVisible();
  await expect(page.getByTestId("explain-back-count")).toHaveText("0 words");
  await page.getByLabel(EXPLAIN).fill("A loop repeats");
  await expect(page.getByTestId("explain-back-count")).toHaveText("3 words");
});

test("an empty or one-word answer is refused with a hint and nothing is sent", async ({
  page,
  api,
}) => {
  const tally = await stubExplain(page, api, () => feedback(POINTS));
  await openLoops(page);
  await page.getByRole("button", { name: "Check my explanation" }).click();
  const panel = page.getByTestId("explain-back-panel");
  await expect(panel.getByRole("alert")).toContainText(
    "Write a sentence or two",
  );
  await page.getByLabel(EXPLAIN).fill("loops");
  await page.getByRole("button", { name: "Check my explanation" }).click();
  await expect(panel.getByRole("alert")).toContainText("Add a few more words");
  expect(tally.posts).toBe(0);
});

test("the checklist shows each key point's result, no score, and asks the tutor about missed points", async ({
  page,
  api,
}) => {
  const tally = await stubExplain(page, api, () => feedback(POINTS));
  await openLoops(page);
  await page.getByLabel(EXPLAIN).fill(GOOD);
  await page.getByRole("button", { name: "Check my explanation" }).click();

  const list = page.getByRole("list", { name: "Key points" });
  await expect(list).toBeVisible();
  await expect(list.getByRole("listitem")).toHaveCount(3);
  await expect(list.locator('[data-result="covered"]')).toHaveCount(1);
  await expect(list.locator('[data-result="missed"]')).toHaveCount(1);
  await expect(list.locator('[data-result="misconception"]')).toHaveCount(1);
  await expect(page.getByText("Misconception", { exact: true })).toBeVisible();
  await expect(page.getByTestId("explain-back-panel")).not.toContainText(
    /score|mastery/i,
  );
  expect(tally.posts).toBe(1);

  const ask = page.getByRole("button", { name: "Ask the tutor about this" });
  await expect(ask).toHaveCount(1);
  await ask.click();
  await expect(page.locator("#tutor-composer")).toHaveValue(
    'I missed this point about Loops: "The condition is checked before every pass.". Can you explain it?',
  );
});

test("a grader that cannot run says nothing was recorded and keeps the text", async ({
  page,
  api,
}) => {
  await api.route("/concepts/*/explain-back", (route) => {
    if (route.request().method() !== "POST") return route.fallback();
    return route.fulfill({
      status: 503,
      contentType: "application/problem+json",
      headers: cors(route),
      body: JSON.stringify({
        code: "grader_unavailable",
        title: "Unavailable",
        status: 503,
      }),
    });
  });
  await page.route(STREAM, (route) => sse(route, "learning"));
  await openLoops(page);
  await page.getByLabel(EXPLAIN).fill(GOOD);
  await page.getByRole("button", { name: "Check my explanation" }).click();
  await expect(
    page.getByTestId("explain-back-panel").getByRole("alert"),
  ).toContainText("Nothing was recorded");
  await expect(page.getByLabel(EXPLAIN)).toHaveValue(GOOD);
});

test("the empty state shows the prompt, a zero count and no hint before anything is written", async ({
  page,
  api,
}) => {
  const tally = await stubExplain(page, api, () => feedback(POINTS));
  await openLoops(page);
  await expect(page.getByLabel(EXPLAIN)).toHaveValue("");
  await expect(page.getByTestId("explain-back-count")).toHaveText("0 words");
  await expect(
    page.getByTestId("explain-back-panel").getByRole("alert"),
  ).toHaveCount(0);
  await expect(
    page.getByRole("button", { name: "Check my explanation" }),
  ).toBeEnabled();
  expect(tally.posts).toBe(0);
});

test("a concept with no key points yet says so and keeps the text", async ({
  page,
  api,
}) => {
  await stubFailure(api, 409, {
    code: "explain_back_unavailable",
    title: "Conflict",
  });
  await page.route(STREAM, (route) => sse(route, "learning"));
  await openLoops(page);
  await page.getByLabel(EXPLAIN).fill(GOOD);
  await page.getByRole("button", { name: "Check my explanation" }).click();
  await expect(
    page.getByTestId("explain-back-panel").getByRole("alert"),
  ).toContainText(
    "There is nothing to check an explanation against for this concept yet.",
  );
  await expect(page.getByRole("list", { name: "Key points" })).toHaveCount(0);
  await expect(page.getByLabel(EXPLAIN)).toHaveValue(GOOD);
});

for (const [label, status, body, headers, message] of [
  [
    "500",
    500,
    { code: "internal_error", title: "Internal error" },
    {},
    /^Something went wrong\. Try again\.$/,
  ],
  [
    "429",
    429,
    { code: "rate_limited", title: "Too many requests" },
    { "retry-after": "7" },
    /^Too many attempts\. Try again in 7 seconds\.$/,
  ],
  [
    "404",
    404,
    { code: "not_found", title: "Not found" },
    {},
    /^Something went wrong\. Try again\.$/,
  ],
] as const) {
  test(`a ${label} on the check keeps the text, shows the reason and records nothing`, async ({
    page,
    api,
  }) => {
    await stubFailure(api, status, body, headers);
    await page.route(STREAM, (route) => sse(route, "learning"));
    await openLoops(page);
    await page.getByLabel(EXPLAIN).fill(GOOD);
    await page.getByRole("button", { name: "Check my explanation" }).click();

    const alert = page.getByTestId("explain-back-panel").getByRole("alert");
    await expect(alert).toHaveText(message);
    await expect(page.getByRole("list", { name: "Key points" })).toHaveCount(0);
    await expect(page.getByLabel(EXPLAIN)).toHaveValue(GOOD);
    await expect(
      page.getByRole("button", { name: "Check my explanation" }),
    ).toBeEnabled();
  });
}

test("the whole check works from the keyboard and missed points reach the tutor", async ({
  page,
  api,
}) => {
  await stubExplain(page, api, () => feedback(POINTS));
  await page.goto(`/topics/${TOPIC}`);
  await expect(page.getByTestId("map-live")).toHaveText("Map ready.");
  await page.locator(".react-flow__node-concept").first().focus();
  await page.keyboard.press("Enter");
  await expect(page.getByTestId("concept-panel")).toBeVisible();

  await tabTo(page, page.getByRole("button", { name: "Explain it back" }));
  await page.keyboard.press("Enter");
  const textarea = page.getByLabel(EXPLAIN);
  await expect(textarea).toBeFocused();
  await page.keyboard.type(GOOD);
  await expect(page.getByTestId("explain-back-count")).toHaveText("17 words");

  await tabTo(page, page.getByRole("button", { name: "Check my explanation" }));
  await page.keyboard.press("Enter");
  // Focus moves onto the checklist's heading, so a screen reader announces the new content.
  await expect(
    page.getByRole("heading", { name: "Explain it back" }),
  ).toBeFocused();

  await tabTo(
    page,
    page.getByRole("button", { name: "Ask the tutor about this" }),
  );
  await page.keyboard.press("Enter");
  await expect(page.locator("#tutor-composer")).toHaveValue(
    'I missed this point about Loops: "The condition is checked before every pass.". Can you explain it?',
  );
});

test("the map loads again only after a recorded explanation moved the state", async ({
  page,
  api,
}) => {
  const tally = await stubExplain(page, api, () =>
    feedback(
      [
        {
          result: "covered",
          text: "A loop repeats a block while a condition holds.",
        },
        {
          result: "covered",
          text: "The condition is checked before every pass.",
        },
      ],
      "learned",
    ),
  );
  await openLoops(page);
  const mapsBefore = tally.maps;
  await page.getByLabel(EXPLAIN).fill(GOOD);
  await page.getByRole("button", { name: "Check my explanation" }).click();

  await expect(page.getByTestId("explain-back-panel")).toContainText(
    "Your map will show the new state when you leave this panel.",
  );
  // Until the learner leaves the panel, the map is not loaded again.
  expect(tally.maps).toBe(mapsBefore);

  await page.getByRole("button", { name: "Done" }).click();
  await expect(page.getByTestId("explain-back-panel")).toHaveCount(0);
  await expect.poll(() => tally.maps).toBeGreaterThan(mapsBefore);
  await expect(page.getByTestId("concept-panel")).toContainText("Learned");
});

test("the explain-back check with no change does not reload the map", async ({
  page,
  api,
}) => {
  const tally = await stubExplain(page, api, () => feedback(POINTS));
  await openLoops(page);
  const mapsBefore = tally.maps;
  await page.getByLabel(EXPLAIN).fill(GOOD);
  await page.getByRole("button", { name: "Check my explanation" }).click();
  await expect(page.getByRole("list", { name: "Key points" })).toBeVisible();
  await expect(page.getByTestId("explain-back-panel")).not.toContainText(
    "Your map will show the new state",
  );
  await page.getByRole("button", { name: "Done" }).click();
  await expect(page.getByTestId("explain-back-panel")).toHaveCount(0);
  expect(tally.maps).toBe(mapsBefore);
});

for (const scheme of ["light", "dark"] as const) {
  test(`the form and the checklist have no axe violations in ${scheme} mode`, async ({
    page,
    api,
  }) => {
    await page.addInitScript(
      (value) => window.localStorage.setItem("synapse-theme", value),
      scheme,
    );
    await stubExplain(page, api, () => feedback(POINTS));
    await openLoops(page);
    if (scheme === "dark")
      await expect(page.locator("html")).toHaveClass(/dark/);
    else await expect(page.locator("html")).not.toHaveClass(/dark/);

    const axe = async () => {
      const results = await new AxeBuilder({ page })
        .include('[data-testid="explain-back-panel"]')
        .analyze();
      expect(results.violations.map((v) => `${v.id}: ${v.help}`)).toEqual([]);
    };
    await axe();

    await page.getByLabel(EXPLAIN).fill(GOOD);
    await page.getByRole("button", { name: "Check my explanation" }).click();
    await expect(page.getByRole("list", { name: "Key points" })).toBeVisible();
    await axe();
  });
}

test.describe("on a narrow phone", () => {
  test.use({ viewport: { width: 360, height: 740 } });

  // Known gap, the same one the quick-check spec records: on a phone the full-screen tutor covers
  // the concept's actions, so "Explain it back" cannot be clicked. Enable this test once the
  // concept actions can be reached at this width.
  test.fixme("the check fits the width with no sideways scroll and can be submitted", async ({
    page,
    api,
  }) => {
    await stubExplain(page, api, () => feedback(POINTS));
    await page.goto(`/topics/${TOPIC}`);
    await expect(page.getByTestId("map-live")).toHaveText("Map ready.");
    await page.locator(".react-flow__node-concept").first().focus();
    await page.keyboard.press("Enter");
    await expect(page.getByTestId("concept-panel")).toBeVisible();
    await page.getByRole("button", { name: "Explain it back" }).click();

    const width = page.viewportSize()!.width;
    const panel = page.getByTestId("explain-back-panel");
    await expect(panel).toBeVisible();
    expect(
      await page.evaluate(
        () => document.documentElement.scrollWidth - window.innerWidth,
      ),
    ).toBeLessThanOrEqual(0);
    const box = await panel.boundingBox();
    expect(box).not.toBeNull();
    expect(box!.x).toBeGreaterThanOrEqual(0);
    expect(box!.x + box!.width).toBeLessThanOrEqual(width);

    await page.getByLabel(EXPLAIN).fill(GOOD);
    await page.getByRole("button", { name: "Check my explanation" }).click();
    await expect(page.getByRole("list", { name: "Key points" })).toBeVisible();
    expect(
      await page.evaluate(
        () => document.documentElement.scrollWidth - window.innerWidth,
      ),
    ).toBeLessThanOrEqual(0);
  });
});
