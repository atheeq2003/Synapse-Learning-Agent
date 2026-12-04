import { expect, type Page, type Route, test } from "@playwright/test";

// The API is stubbed: the probe offer, the check card and the map's prune and unfold motion are
// under test, not the model. The map is a chain a -> b -> c -> root; the probe asks about c first.

const TOPIC = "11111111-1111-4111-8111-111111111111";
const STREAM = `**/v1/topics/${TOPIC}/map/stream`;
const PROBE = "66666666-6666-4666-8666-666666666666";
const CONCEPT = { root: "55555555-5555-4555-8555-555555555555", a: "a1111111-1111-4111-8111-111111111111", b: "b2222222-2222-4222-8222-222222222222", c: "c3333333-3333-4333-8333-333333333333" };

let pruned = false;

function frames() {
  const node = (ref: string, name: string, depth: number) => ({ type: "map.node", ref, name, description: `About ${name}`, depth });
  const state = (ref: keyof typeof CONCEPT) => ({
    ref,
    concept_id: CONCEPT[ref],
    state: pruned && ref !== "root" ? "known" : "unknown",
    visible: !(pruned && ref !== "root"),
    revealable: pruned && ref !== "root",
  });
  return [
    node("root", "Python", 0),
    node("c", "Loops", 1),
    node("b", "Variables", 2),
    node("a", "Syntax", 3),
    { type: "map.edge", src: "c", dst: "root", edge_type: "prerequisite_of" },
    { type: "map.edge", src: "b", dst: "c", edge_type: "prerequisite_of" },
    { type: "map.edge", src: "a", dst: "b", edge_type: "prerequisite_of" },
    { type: "map.states", nodes: (["root", "c", "b", "a"] as const).map(state), known_hidden: pruned ? 3 : 0 },
    { type: "map.path", order: pruned ? [] : ["a", "b", "c"] },
    { type: "map.done", base_map_id: "22222222-2222-4222-8222-222222222222", nodes: 4, edges: 3, dropped_edges: [] },
  ].map((event, index) => ({ id: `${index + 1}-0`, event }));
}

function sse(route: Route) {
  const lines = ["retry: 100", ""];
  for (const { id, event } of frames()) {
    lines.push(`id: ${id}`, `event: ${event.type}`, `data: ${JSON.stringify({ v: 1, ...event })}`, "");
  }
  const origin = route.request().headers().origin ?? "*";
  return route.fulfill({
    status: 200,
    contentType: "text/event-stream",
    headers: { "access-control-allow-origin": origin, "access-control-allow-credentials": "true", "cache-control": "no-cache" },
    body: `${lines.join("\n")}\n`,
  });
}

const asked = (concept: keyof typeof CONCEPT, id: string, stem: string) => ({
  concept_id: CONCEPT[concept],
  outcome: "pending",
  question: { id, level: "apply", kind: "mcq", stem, options: ["The right one", "A wrong one", "Another wrong one"] },
  inferred_concept_ids: [],
  opened_concept_ids: [],
});
const settled = (concept: keyof typeof CONCEPT, outcome: string, extra: object = {}) => ({
  concept_id: CONCEPT[concept],
  outcome,
  question: null,
  inferred_concept_ids: [],
  opened_concept_ids: [],
  ...extra,
});
const probe = (items: object[], status = "active") => ({ id: PROBE, topic_id: TOPIC, status, items });

async function stubs(page: Page) {
  pruned = false;
  await page.route("**/v1/me", (route) =>
    route.fulfill({ json: { id: "u1", email: "dana@example.test", email_confirmed: true, created_at: "2026-12-01T00:00:00Z" } }),
  );
  await page.route("**/v1/instance", (route) =>
    route.fulfill({
      json: {
        mode: "self_host",
        oauth_providers: [],
        flags: { billing: false, budgets: false, byo_keys: false, demo: false, email: false, push: false, reminders: false, require_email_confirmation: false },
      },
    }),
  );
  await page.route("**/v1/status", (route) => route.fulfill({ json: { breaker_open: false, resets_at: null } }));
  await page.route(STREAM, sse);
}

/** Records the most nodes that were ever leaving or unfolding at once (the motion is brief). */
async function watchMotion(page: Page) {
  await page.evaluate(() => {
    const seen = { leaving: 0, unfold: 0 };
    (window as unknown as { __motion: typeof seen }).__motion = seen;
    new MutationObserver(() => {
      seen.leaving = Math.max(seen.leaving, document.querySelectorAll("[data-leaving]").length);
      seen.unfold = Math.max(seen.unfold, document.querySelectorAll("[data-unfold]").length);
    }).observe(document.body, { subtree: true, attributes: true, childList: true });
  });
}
const motion = (page: Page) => page.evaluate(() => (window as unknown as { __motion: { leaving: number; unfold: number } }).__motion);

async function openAndStart(page: Page) {
  let offers = 0;
  await page.route(`**/v1/topics/${TOPIC}/probe`, (route) => {
    if (route.request().method() === "POST") {
      return route.fulfill({ json: probe([asked("c", "qc", "What does a loop do?"), asked("b", "qb", "What is a variable?"), asked("a", "qa", "What is syntax?")]) });
    }
    offers += 1;
    return route.fulfill({ json: { status: offers === 1 ? "preparing" : "ready", ready_concepts: offers === 1 ? 2 : 3, probe: null } });
  });
  await page.goto(`/topics/${TOPIC}`);
  await expect(page.getByTestId("map-live")).toHaveText("Map ready.");
  await expect(page.getByTestId("probe-offer")).toContainText("Preparing your 60-second check…");
  await expect(page.getByTestId("probe-start")).toHaveCount(0);
  await expect(page.getByTestId("probe-offer")).toContainText("Take a 60-second check to skip what you already know?", { timeout: 8000 });
  await watchMotion(page);
  await page.getByTestId("probe-start").click();
  await expect(page.getByTestId("check-card")).toBeFocused();
  await expect(page.getByText("What does a loop do?")).toBeVisible();
}

async function answer(page: Page, key: string) {
  await page.keyboard.press(key);
  await page.keyboard.press("s");
  await page.keyboard.press("Enter");
}

test.beforeEach(async ({ page }) => {
  await stubs(page);
});

test("Not now hides the offer and nothing starts", async ({ page }) => {
  let starts = 0;
  await page.route(`**/v1/topics/${TOPIC}/probe`, (route) => {
    if (route.request().method() === "POST") starts += 1;
    return route.fulfill({ json: { status: "ready", ready_concepts: 4, probe: null } });
  });
  await page.goto(`/topics/${TOPIC}`);
  await page.getByRole("button", { name: "Not now" }).click();
  await expect(page.getByTestId("probe-offer")).toHaveCount(0);
  expect(starts).toBe(0);
});

test("a pass: the proved concepts shrink toward their dependent, then the map hides them", async ({ page }) => {
  await page.route("**/v1/questions/qc/answers", (route) => {
    pruned = true; // the API has recorded the pass; the next map load hides what it proved
    return route.fulfill({ json: { answer_id: "a1", status: "graded", passed: true } });
  });
  await page.route(`**/v1/probes/${PROBE}`, (route) =>
    route.fulfill({
      json: probe([
        settled("c", "passed", { inferred_concept_ids: [CONCEPT.b, CONCEPT.a] }),
        settled("b", "skipped"),
        settled("a", "skipped"),
      ], "done"),
    }),
  );
  await openAndStart(page);
  await answer(page, "1");
  await expect(page.getByTestId("check-result")).toHaveText("Correct.");
  await expect(page.locator(".react-flow__node-concept")).toHaveCount(0, { timeout: 5000 });
  expect((await motion(page)).leaving).toBe(3); // c, b and a each shrank
  await expect(page.getByTestId("map-live")).toHaveText("Map ready.");
  await expect(page.getByText("3 known concepts hidden")).toBeVisible();
  await page.keyboard.press("Enter"); // Finish
  await expect(page.getByTestId("probe-panel")).toHaveCount(0);
});

test("a fail: the concepts below unfold one after another and nothing is pruned", async ({ page }) => {
  await page.route("**/v1/questions/qc/answers", (route) =>
    route.fulfill({ json: { answer_id: "a1", status: "graded", passed: false } }),
  );
  await page.route(`**/v1/probes/${PROBE}`, (route) =>
    route.fulfill({
      json: probe([
        settled("c", "failed", { opened_concept_ids: [CONCEPT.a, CONCEPT.b] }),
        asked("b", "qb", "What is a variable?"),
        asked("a", "qa", "What is syntax?"),
      ]),
    }),
  );
  await openAndStart(page);
  await answer(page, "2");
  await expect(page.getByTestId("check-result")).toHaveText("Not quite.");
  await expect.poll(async () => (await motion(page)).unfold).toBe(2);
  expect((await motion(page)).leaving).toBe(0);
  await expect(page.locator("[data-unfold]")).toHaveCount(0, { timeout: 3000 }); // the motion ends
  await expect(page.locator(".react-flow__node-concept")).toHaveCount(3); // all still on the map
  await page.keyboard.press("Enter"); // Next: the next question
  await expect(page.getByText("What is a variable?")).toBeVisible();
});

test.describe("with reduced motion", () => {
  test.use({ reducedMotion: "reduce" });

  test("a pass updates the map with no shrinking", async ({ page }) => {
    await page.route("**/v1/questions/qc/answers", (route) => {
      pruned = true;
      return route.fulfill({ json: { answer_id: "a1", status: "graded", passed: true } });
    });
    await page.route(`**/v1/probes/${PROBE}`, (route) =>
      route.fulfill({
        json: probe([
          settled("c", "passed", { inferred_concept_ids: [CONCEPT.b, CONCEPT.a] }),
          settled("b", "skipped"),
          settled("a", "skipped"),
        ], "done"),
      }),
    );
    await openAndStart(page);
    await answer(page, "1");
    await expect(page.locator(".react-flow__node-concept")).toHaveCount(0, { timeout: 5000 });
    expect((await motion(page)).leaving).toBe(0);
  });

  test("a fail opens the concepts below with no unfolding", async ({ page }) => {
    await page.route("**/v1/questions/qc/answers", (route) =>
      route.fulfill({ json: { answer_id: "a1", status: "graded", passed: false } }),
    );
    await page.route(`**/v1/probes/${PROBE}`, (route) =>
      route.fulfill({
        json: probe([settled("c", "failed", { opened_concept_ids: [CONCEPT.a, CONCEPT.b] }), asked("b", "qb", "What is a variable?")]),
      }),
    );
    await openAndStart(page);
    await answer(page, "2");
    await expect(page.getByTestId("check-result")).toHaveText("Not quite.");
    expect((await motion(page)).unfold).toBe(0);
  });
});
