import type { Locator, Page, Route } from "@playwright/test";

import { type Api, cors, expect } from "./fixtures";

// Stubs shared by the refresh specs (see fixtures.ts). The learner opens Attention, which needs
// Vanishing gradients (Fading) first: the offer card names it and offers one review of it.

export const TOPIC = "11111111-1111-4111-8111-111111111111";
export const STREAM = `/topics/${TOPIC}/map/stream`;
export const ROOT = "66666666-6666-4666-8666-666666666666";
export const GRADIENTS = "55555555-5555-4555-8555-555555555556";
export const ATTENTION = "44444444-4444-4444-8444-444444444445";
export const QUESTION = "77777777-7777-4777-8777-777777777778";

export const frames = [
  { id: "1-0", event: { type: "map.node", ref: "root", name: "Transformers", description: "About it", depth: 0 } },
  { id: "2-0", event: { type: "map.node", ref: "gradients", name: "Vanishing gradients", description: "About it", depth: 1 } },
  { id: "2-1", event: { type: "map.node", ref: "attention", name: "Attention", description: "About attention", depth: 1 } },
  { id: "3-0", event: { type: "map.edge", src: "gradients", dst: "attention", edge_type: "prerequisite_of" } },
  {
    id: "4-0",
    event: {
      type: "map.states",
      nodes: [
        { ref: "root", concept_id: ROOT, state: "unknown", visible: true, revealable: false },
        { ref: "gradients", concept_id: GRADIENTS, state: "fading", visible: true, revealable: false },
        { ref: "attention", concept_id: ATTENTION, state: "unknown", visible: true, revealable: false },
      ],
      known_hidden: 0,
    },
  },
  { id: "5-0", event: { type: "map.path", order: ["attention"] } },
  { id: "6-0", event: { type: "map.done", base_map_id: "22222222-2222-4222-8222-222222222222", nodes: 3, edges: 1, dropped_edges: [] } },
];

export const offer = {
  offer: { concept_id: GRADIENTS, name: "Vanishing gradients", state: "fading" },
};

export const review = {
  item: {
    concept_id: GRADIENTS,
    concept_name: "Vanishing gradients",
    topic_name: "Transformers",
    last_reviewed_days_ago: 30,
    start_state: "fading",
    question: {
      id: QUESTION,
      level: "recall",
      kind: "mcq",
      stem: "What does a vanishing gradient do to early layers?",
      options: ["It shrinks their updates", "It grows them"],
    },
  },
  grading_available: true,
  grading_resets_on: null,
};

/** Counts the map streams the page opens, so a reload after the panel closes can be seen. */
export function streamFrom(counter: { streams: number }) {
  return (route: Route) => {
    counter.streams += 1;
    const lines = ["retry: 100", ""];
    for (const { id, event } of frames) {
      lines.push(`id: ${id}`, `event: ${event.type}`, `data: ${JSON.stringify({ v: 1, ...event })}`, "");
    }
    return route.fulfill({
      status: 200,
      contentType: "text/event-stream",
      headers: { ...cors(route), "cache-control": "no-cache" },
      body: `${lines.join("\n")}\n`,
    });
  };
}

/** Opens the topic's map and the tutor on Attention, the concept with a weak prerequisite. */
export async function openAttention(page: Page, api: Api, counter = { streams: 0 }) {
  await api.route(STREAM, streamFrom(counter));
  await page.goto(`/topics/${TOPIC}`);
  await page.getByTestId("path-chip").click();
  await expect(page.getByTestId("tutor-panel")).toBeVisible();
}

/** Answers a path with a problem of the given status; a preflight gets its 204. */
export function failWith(
  api: Api,
  path: string,
  status: number,
  code: string,
  headers: Record<string, string> = {},
) {
  return api.route(path, (route) => {
    if (route.request().method() === "OPTIONS") return route.fulfill({ status: 204, headers: cors(route) });
    return route.fulfill({
      status,
      contentType: "application/problem+json",
      headers: cors(route, headers),
      body: JSON.stringify({ code, title: code, status }),
    });
  });
}

/** Moves keyboard focus forward with Tab until the target has it. */
export async function tabTo(page: Page, target: Locator) {
  for (let presses = 0; presses < 60; presses += 1) {
    if (await target.evaluate((el) => el === document.activeElement)) return;
    await page.keyboard.press("Tab");
  }
  throw new Error("the element never received keyboard focus");
}
