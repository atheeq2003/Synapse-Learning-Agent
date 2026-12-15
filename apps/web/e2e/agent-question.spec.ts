import type { Page, Route } from "@playwright/test";

import { DEFAULT_THREAD, cors, expect, test } from "./fixtures";

// A tutor reply that asks a checked question. The learner answers it under the reply, and the answer
// is graded by the answer route (the only path that records evidence). The API is stubbed.

const TOPIC = "11111111-1111-4111-8111-111111111111";
const STREAM = `**/v1/topics/${TOPIC}/map/stream`;
const LOOPS = "33333333-3333-4333-8333-333333333333";
const THREAD = DEFAULT_THREAD.id;
const QUESTION = "66666666-6666-4666-8666-666666666666";
const REPLY = "88888888-8888-4888-8888-888888888888";

const STEM = "What does a for loop do?";
const OPTIONS = ["Repeats a block", "Defines a class", "Imports a module"];

const frame = (event: object) => `event: ${(event as { type: string }).type}\ndata: ${JSON.stringify({ v: 1, ...event })}\n\n`;

function mapStream(route: Route) {
  const body = [
    frame({ type: "map.node", ref: "root", name: "Python", description: "About it", depth: 0 }),
    frame({ type: "map.node", ref: "loops", name: "Loops", description: "About loops", depth: 1 }),
    frame({ type: "map.edge", src: "loops", dst: "root", edge_type: "prerequisite_of" }),
    frame({
      type: "map.states",
      nodes: [
        { ref: "root", concept_id: "55555555-5555-4555-8555-555555555555", state: "unknown", visible: true, revealable: false },
        { ref: "loops", concept_id: LOOPS, state: "unknown", visible: true, revealable: false },
      ],
      known_hidden: 0,
    }),
    frame({ type: "map.path", order: ["loops"] }),
    frame({ type: "map.done", base_map_id: "22222222-2222-4222-8222-222222222222", nodes: 2, edges: 1, dropped_edges: [] }),
  ].join("");
  return route.fulfill({
    status: 200,
    contentType: "text/event-stream",
    headers: cors(route, { "cache-control": "no-cache" }),
    body: `retry: 100\n\n${body}`,
  });
}

const THREAD_WITH_QUESTION = {
  id: THREAD,
  concept_id: LOOPS,
  messages: [
    {
      id: REPLY,
      role: "assistant",
      content: "A for loop repeats a block once per item. Next, one short question follows.",
      status: "complete",
      error_code: null,
      created_at: "2026-12-05T10:00:00Z",
      relate: null,
      question: { id: QUESTION, level: "recall", stem: STEM, options: OPTIONS },
    },
  ],
};

async function openTutor(page: Page) {
  await page.route(STREAM, mapStream);
  await page.goto(`/topics/${TOPIC}`);
  await expect(page.getByTestId("map-live")).toHaveText("Map ready.");
  await page.getByTestId("path-chip").click();
  await expect(page.getByTestId("tutor-panel")).toBeVisible();
}

test("the question an agent reply asks is shown under the reply and checked through the answer route", async ({
  page,
  api,
}) => {
  await api.json(`/concepts/${LOOPS}/thread`, THREAD_WITH_QUESTION);
  let sent: unknown = null;
  await api.route(`/questions/${QUESTION}/answers`, (route) => {
    if (route.request().method() === "OPTIONS") return route.fulfill({ status: 204, headers: cors(route) });
    sent = route.request().postDataJSON();
    return route.fulfill({
      json: { answer_id: "77777777-7777-4777-8777-777777777777", status: "graded", passed: true, rubric_version: null },
      headers: cors(route),
    });
  });

  await openTutor(page);
  const panel = page.getByTestId("tutor-panel");
  const question = panel.getByTestId("tutor-question");
  await expect(question.getByRole("group", { name: STEM })).toBeVisible();
  const check = question.getByRole("button", { name: "Check answer" });
  await expect(check).toBeDisabled();

  await question.getByRole("radio", { name: OPTIONS[0] }).check();
  await check.click();
  await expect(question.getByRole("status")).toHaveText("Correct.");
  expect(sent).toMatchObject({ selected_index: 0 });
});
