import { expect, type Page, type Route, test } from "@playwright/test";

// The API is stubbed: the check card's behaviour is under test, not the model. After the page
// is open, every step below uses the keyboard only (K, 1-4, S / G, Enter, Tab, Ctrl+Enter).

const TOPIC = "11111111-1111-4111-8111-111111111111";
const STREAM = `**/v1/topics/${TOPIC}/map/stream`;
const LOOPS = "33333333-3333-4333-8333-333333333333";
const VERIFICATION = "44444444-4444-4444-8444-444444444444";

const frames = [
  { id: "1-0", event: { type: "map.node", ref: "root", name: "Python", description: "About it", depth: 0 } },
  { id: "2-0", event: { type: "map.node", ref: "loops", name: "Loops", description: "About loops", depth: 1 } },
  { id: "3-0", event: { type: "map.edge", src: "loops", dst: "root", edge_type: "prerequisite_of" } },
  {
    id: "4-0",
    event: {
      type: "map.states",
      nodes: [
        { ref: "root", concept_id: "55555555-5555-4555-8555-555555555555", state: "unknown", visible: true, revealable: false },
        { ref: "loops", concept_id: LOOPS, state: "unknown", visible: true, revealable: false },
      ],
      known_hidden: 0,
    },
  },
  { id: "5-0", event: { type: "map.path", order: ["loops"] } },
  {
    id: "6-0",
    event: { type: "map.done", base_map_id: "22222222-2222-4222-8222-222222222222", nodes: 2, edges: 1, dropped_edges: [] },
  },
];

function sse(route: Route) {
  const lines = ["retry: 100", ""];
  for (const { id, event } of frames) {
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

const question = (id: string, kind: "mcq" | "free_text", level: "recall" | "apply", answered = false) => ({
  id,
  level,
  kind,
  stem: kind === "mcq" ? "What does a for loop do?" : "Explain when a while loop stops.",
  options: kind === "mcq" ? ["Repeats a block", "Defines a class", "Imports a module"] : [],
  answered,
});
const verification = (over: object) => ({
  id: VERIFICATION,
  concept_id: LOOPS,
  status: "verifying",
  chip: "Verifying",
  questions: [question("q1", "mcq", "recall"), question("q2", "free_text", "apply")],
  ...over,
});

async function stubs(page: Page) {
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
  await page.route("**/v1/topics/*/probe", (route) => route.fulfill({ json: { status: "preparing", ready_concepts: 0, probe: null } }));
  // Opening a node or chip opens the tutor: stub its thread too, so a faked session never meets a real 401.
  await page.route("**/v1/concepts/*/thread", (route) =>
    route.request().method() === "OPTIONS"
      ? route.fulfill({ status: 204, headers: { "access-control-allow-origin": route.request().headers().origin ?? "*", "access-control-allow-credentials": "true", "access-control-allow-headers": "content-type, x-synapse-csrf", "access-control-allow-methods": "POST, OPTIONS" } })
      : route.fulfill({
          headers: { "access-control-allow-origin": route.request().headers().origin ?? "*", "access-control-allow-credentials": "true" },
          json: { id: "77777777-7777-4777-8777-777777777777", concept_id: "33333333-3333-4333-8333-333333333333", messages: [{ id: "88888888-8888-4888-8888-888888888888", role: "assistant", content: "Hello", status: "complete", error_code: null, created_at: "2026-12-05T10:00:00Z" }] },
        }),
  );
  await page.route(STREAM, sse);
}

async function selectLoops(page: Page) {
  await page.goto(`/topics/${TOPIC}`);
  await expect(page.getByTestId("map-live")).toHaveText("Map ready.");
  await page.locator(".react-flow__node-concept").first().focus();
  await page.keyboard.press("Enter");
  await expect(page.getByTestId("concept-panel")).toBeVisible();
}

test.beforeEach(async ({ page }) => {
  await stubs(page);
});

test("I know this: answer both questions with the keyboard only", async ({ page }) => {
  await page.route(`**/v1/concepts/${LOOPS}/know`, (route) => route.fulfill({ json: verification({}) }));
  await page.route("**/v1/questions/q1/answers", (route) =>
    route.fulfill({ json: { answer_id: "a1", status: "graded", passed: true } }),
  );
  await page.route("**/v1/questions/q2/answers", (route) =>
    route.fulfill({ json: { answer_id: "a2", status: "pending", passed: null } }),
  );
  let reads = 0;
  await page.route(`**/v1/verifications/${VERIFICATION}`, (route) => {
    reads += 1;
    return route.fulfill({ json: verification({ questions: [question("q1", "mcq", "recall", true), question("q2", "free_text", "apply")] }) });
  });
  await selectLoops(page);

  await page.keyboard.press("k");
  const card = page.getByTestId("check-card");
  await expect(card).toBeFocused();
  await expect(page.getByTestId("level-tag")).toHaveText("Recall");
  await expect(page.getByTestId("node-chip")).toHaveText("Verifying");
  await expect(page.getByRole("button", { name: "Skip check" })).toBeVisible();

  // Nothing is preselected: Submit stays off until an option and a confidence are set.
  await expect(page.getByTestId("check-submit")).toBeDisabled();
  await page.keyboard.press("1");
  await expect(page.getByTestId("check-submit")).toBeDisabled();
  await page.keyboard.press("s");
  await expect(page.getByTestId("check-submit")).toBeEnabled();
  await page.keyboard.press("Enter");
  await expect(page.getByTestId("check-result")).toHaveText("Correct.");
  await expect(card).toHaveAttribute("data-result", "correct");
  await page.keyboard.press("Enter"); // next

  await expect(page.getByTestId("level-tag")).toHaveText("Apply");
  await expect(page.getByText("Explain when a while loop stops.")).toBeVisible();
  await page.keyboard.press("Tab"); // the textarea
  await page.keyboard.type("It stops when its condition is false.");
  await page.keyboard.press("Tab"); // Sure
  await page.keyboard.press("Enter");
  await page.keyboard.press("Control+Enter");
  await expect(page.getByTestId("check-result")).toContainText("Grade pending");
  await expect(page.getByLabel("Your answer")).toHaveClass(/border-dotted/);
  await page.keyboard.press("Enter"); // finish: the answer is still waiting for its grade
  expect(reads).toBe(2); // one read after each question
  await expect(page.getByText("Your answers are waiting to be graded. Nothing has changed yet.")).toBeVisible();
});

test("Preparing questions, then Verifying", async ({ page }) => {
  await page.route(`**/v1/concepts/${LOOPS}/know`, (route) =>
    route.fulfill({ json: verification({ status: "preparing", chip: "Preparing questions", questions: [] }) }),
  );
  await page.route(`**/v1/verifications/${VERIFICATION}`, (route) => route.fulfill({ json: verification({}) }));
  await selectLoops(page);
  await page.keyboard.press("k");
  await expect(page.getByTestId("node-chip")).toHaveText("Preparing questions");
  await expect(page.getByTestId("node-chip")).toHaveText("Verifying", { timeout: 6000 });
  await expect(page.getByTestId("check-card")).toBeVisible();
});

test("Skip check drops the verification and changes nothing", async ({ page }) => {
  let dropped = 0;
  await page.route(`**/v1/concepts/${LOOPS}/know`, (route) => route.fulfill({ json: verification({}) }));
  await page.route(`**/v1/verifications/${VERIFICATION}`, (route) => {
    if (route.request().method() === "DELETE") dropped += 1;
    return route.fulfill({ json: verification({ status: "dropped", chip: null }) });
  });
  await selectLoops(page);
  await page.keyboard.press("k");
  await expect(page.getByTestId("check-card")).toBeVisible();
  const skip = page.getByRole("button", { name: "Skip check" });
  for (let step = 0; step < 12 && !(await skip.evaluate((el) => el === document.activeElement)); step += 1) {
    await page.keyboard.press("Tab");
  }
  await expect(skip).toBeFocused();
  await page.keyboard.press("Enter");
  await expect(page.getByText("Check skipped. Nothing changed.")).toBeVisible();
  await expect(page.getByTestId("node-chip")).toHaveCount(0);
  expect(dropped).toBe(1);
  await expect(page.locator('[data-testid="concept-node"]').first()).toHaveAttribute("data-knowledge", "unknown");
});

test("I don't know this (U) asks the API and reloads the map", async ({ page }) => {
  let calls = 0;
  await page.route(`**/v1/concepts/${LOOPS}/dont-know`, (route) => {
    calls += 1;
    return route.fulfill({ json: { concept_id: LOOPS, state: "unknown" } });
  });
  await selectLoops(page);
  await page.keyboard.press("u");
  await expect.poll(() => calls).toBe(1);
  await expect(page.getByTestId("map-live")).toHaveText("Map ready.");
});
