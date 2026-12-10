import type { Route } from "@playwright/test";

import { cors, expect, test } from "./fixtures";

// Concept states on the map, in the check card and on the Memory page, with the API stubbed. The
// API decides each state and each misconception flag; the page only shows them (Concept State
// Language): four states, each with its own outline and glyph, a rose dot on a node and a
// "Misconception" pill beside a state chip.

const TOPIC = "11111111-1111-4111-8111-111111111111";
const ROOT = "55555555-5555-4555-8555-555555555555";
const LOOPS = "33333333-3333-4333-8333-333333333333";
const LISTS = "66666666-6666-4666-8666-666666666666";
const CONDITIONS = "77777777-7777-4777-8777-777777777777";
const FUNCTIONS = "88888888-8888-4888-8888-888888888888";
const VERIFICATION = "44444444-4444-4444-8444-444444444444";

const frames = [
  { id: "1-0", event: { type: "map.node", ref: "root", name: "Python", description: "About it", depth: 0 } },
  { id: "2-0", event: { type: "map.node", ref: "loops", name: "Loops", description: "About loops", depth: 1 } },
  { id: "3-0", event: { type: "map.node", ref: "lists", name: "Lists", description: "About lists", depth: 1 } },
  { id: "4-0", event: { type: "map.node", ref: "conditions", name: "Conditions", description: "About ifs", depth: 1 } },
  { id: "4-1", event: { type: "map.node", ref: "functions", name: "Functions", description: "About defs", depth: 1 } },
  {
    id: "5-0",
    event: {
      type: "map.states",
      nodes: [
        { ref: "root", concept_id: ROOT, state: "unknown", visible: true, revealable: false },
        { ref: "loops", concept_id: LOOPS, state: "learning", visible: true, revealable: false, misconception: true },
        { ref: "lists", concept_id: LISTS, state: "fading", visible: true, revealable: false },
        { ref: "functions", concept_id: FUNCTIONS, state: "unknown", visible: true, revealable: false },
        { ref: "conditions", concept_id: CONDITIONS, state: "learned", visible: false, revealable: true },
      ],
      known_hidden: 1,
    },
  },
  { id: "6-0", event: { type: "map.path", order: ["loops", "lists", "functions"] } },
  {
    id: "7-0",
    event: { type: "map.done", base_map_id: "22222222-2222-4222-8222-222222222222", nodes: 5, edges: 0, dropped_edges: [] },
  },
];

function sse(route: Route) {
  const lines = ["retry: 100", ""];
  for (const { id, event } of frames) {
    lines.push(`id: ${id}`, `event: ${event.type}`, `data: ${JSON.stringify({ v: 1, ...event })}`, "");
  }
  return route.fulfill({
    status: 200,
    contentType: "text/event-stream",
    headers: cors(route, { "cache-control": "no-cache" }),
    body: `${lines.join("\n")}\n`,
  });
}

const question = (id: string, level: "recall" | "apply", answered = false) => ({
  id,
  level,
  kind: "mcq",
  stem: "What does a for loop do?",
  options: ["Repeats a block", "Defines a class", "Imports a module"],
  answered,
});

test.beforeEach(async ({ page }) => {
  await page.route(`**/v1/topics/${TOPIC}/map/stream`, sse);
});

test("the map draws the four states, and an open misconception shows as a dot", async ({ page }) => {
  await page.goto(`/topics/${TOPIC}`);
  await expect(page.getByTestId("map-live")).toHaveText("Map ready.");

  await expect(page.locator('[data-knowledge="unknown"]')).toHaveCount(1);
  await expect(page.locator('[data-knowledge="learning"]')).toHaveCount(1);
  await expect(page.locator('[data-knowledge="fading"]')).toHaveCount(1);
  await expect(page.locator('[data-knowledge="learned"]')).toHaveCount(0); // pruned until Reveal

  // The flagged node names its misconception in its label and carries the rose dot.
  const loops = page.locator('[data-testid="concept-node"][data-knowledge="learning"]');
  await expect(loops).toHaveAttribute("aria-label", /^Loops, Learning, misconception open/);
  await expect(loops.getByTestId("misconception-dot")).toHaveCount(1);
  const lists = page.locator('[data-testid="concept-node"][data-knowledge="fading"]');
  await expect(lists).toHaveAttribute("aria-label", /^Lists, Fading/);
  await expect(lists.getByTestId("misconception-dot")).toHaveCount(0);

  // The learned node is pruned by the API: Reveal brings it back, drawn faded.
  await page.getByRole("button", { name: "1 known concept hidden · Reveal" }).click();
  await expect(page.locator('[data-knowledge="learned"]')).toHaveClass(/opacity-40/);
});

test("a wrong answer tagged Sure is sent with that tag, and the panel shows the state and the flag", async ({
  page,
  api,
}) => {
  let body: unknown = null;
  await page.route(`**/v1/concepts/${LOOPS}/know`, (route) =>
    route.fulfill({
      json: {
        id: VERIFICATION,
        concept_id: LOOPS,
        status: "verifying",
        chip: "Verifying",
        questions: [question("q1", "recall"), question("q2", "apply")],
      },
    }),
  );
  await api.route("/questions/q1/answers", async (route) => {
    body = route.request().postDataJSON();
    await route.fulfill({
      status: 200,
      json: { answer_id: "a1", status: "graded", passed: false, rubric_version: null },
      headers: cors(route),
    });
  });
  await api.route(`/verifications/${VERIFICATION}`, (route) =>
    route.fulfill({
      json: {
        id: VERIFICATION,
        concept_id: LOOPS,
        status: "verifying",
        chip: "Verifying",
        questions: [{ ...question("q1", "recall"), answered: true }, question("q2", "apply")],
      },
    }),
  );

  await page.goto(`/topics/${TOPIC}`);
  await expect(page.getByTestId("map-live")).toHaveText("Map ready.");
  await page.locator(".react-flow__node-concept").filter({ hasText: "Loops" }).focus();
  await page.keyboard.press("Enter");
  const panel = page.getByTestId("concept-panel");
  await expect(panel).toBeVisible();
  await expect(page.getByTestId("panel-state-chip")).toHaveAttribute("data-state", "learning");
  await expect(panel.getByTestId("misconception-pill")).toHaveText("Misconception");

  await page.keyboard.press("k");
  await expect(page.getByTestId("check-card")).toBeFocused();
  await page.keyboard.press("2"); // a wrong option
  await page.keyboard.press("s"); // Sure
  await page.keyboard.press("Enter");
  await expect(page.getByTestId("check-result")).toHaveText("Not quite.");
  expect(body).toEqual({
    idempotency_key: expect.any(String),
    selected_index: 1,
    confidence: "sure",
  });
});

test("Memory shows a Fading state and the misconception pill beside it", async ({ page, api }) => {
  await api.json("/memory*", {
    items: [
      {
        concept_id: LISTS,
        name: "Lists",
        topics: [{ topic_id: TOPIC, name: "Python" }],
        state: "fading",
        misconception: true,
        last_activity: "2026-12-06T10:00:00Z",
        notes: 0,
      },
    ],
    next_cursor: null,
  });
  await page.goto("/memory");
  const row = page.getByRole("row", { name: /Lists/ });
  await expect(row.getByTestId("state-chip")).toHaveText("FadingMisconception");
  await expect(row.getByTestId("misconception-pill")).toBeVisible();
});
