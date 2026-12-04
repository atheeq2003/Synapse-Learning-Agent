import AxeBuilder from "@axe-core/playwright";
import { expect, type Page, type Route, test } from "@playwright/test";

// The API is stubbed (every call the page makes, including the probe offer, so a faked session never
// reaches a real 401): the tutor panel is under test, not the model.

const TOPIC = "11111111-1111-4111-8111-111111111111";
const STREAM = `**/v1/topics/${TOPIC}/map/stream`;
const LOOPS = "33333333-3333-4333-8333-333333333333";
const THREAD = "77777777-7777-4777-8777-777777777777";
const REPLY = "88888888-8888-4888-8888-888888888888";
const LEARNER = "99999999-9999-4999-8999-999999999999";
const OTHER = "55555555-5555-4555-8555-555555555556";
const OTHER_THREAD = "66666666-6666-4666-8666-666666666666";

const frames = [
  { id: "1-0", event: { type: "map.node", ref: "root", name: "Python", description: "About it", depth: 0 } },
  { id: "2-0", event: { type: "map.node", ref: "loops", name: "Loops", description: "About loops", depth: 1 } },
  { id: "2-1", event: { type: "map.node", ref: "ifs", name: "Conditionals", description: "About ifs", depth: 1 } },
  { id: "3-0", event: { type: "map.edge", src: "loops", dst: "root", edge_type: "prerequisite_of" } },
  {
    id: "4-0",
    event: {
      type: "map.states",
      nodes: [
        { ref: "root", concept_id: "55555555-5555-4555-8555-555555555555", state: "unknown", visible: true, revealable: false },
        { ref: "loops", concept_id: LOOPS, state: "unknown", visible: true, revealable: false },
        { ref: "ifs", concept_id: OTHER, state: "unknown", visible: true, revealable: false },
      ],
      known_hidden: 0,
    },
  },
  { id: "5-0", event: { type: "map.path", order: ["loops"] } },
  { id: "6-0", event: { type: "map.done", base_map_id: "22222222-2222-4222-8222-222222222222", nodes: 3, edges: 1, dropped_edges: [] } },
];

const cors = (route: Route) => ({
  "access-control-allow-origin": route.request().headers().origin ?? "*",
  "access-control-allow-credentials": "true",
  "access-control-allow-headers": "content-type, x-synapse-csrf",
  "access-control-allow-methods": "GET, POST, OPTIONS",
});

function sse(route: Route) {
  const lines = ["retry: 100", ""];
  for (const { id, event } of frames) {
    lines.push(`id: ${id}`, `event: ${event.type}`, `data: ${JSON.stringify({ v: 1, ...event })}`, "");
  }
  return route.fulfill({ status: 200, contentType: "text/event-stream", headers: { ...cors(route), "cache-control": "no-cache" }, body: `${lines.join("\n")}\n` });
}

const frame = (event: object) => `event: ${(event as { type: string }).type}\ndata: ${JSON.stringify({ v: 1, ...event })}\n\n`;
const start = { type: "msg.start", thread_id: THREAD, learner_message_id: LEARNER, message_id: REPLY };

const ANSWER = [
  "A **loop** repeats a block.\n\n",
  "It runs $n$ times, so the cost is\n\n$$\nT(n) = \\sum_{i=1}^{n} i\n$$\n\n",
  "```python\nfor i in range(3):\n    print(i)\n```\n\n",
  "```mermaid\ngraph TD; A-->B\n```\n",
];

let sent: { content?: string | null; retry_message_id?: string | null }[] = [];
let failFirst = false;
// A test sets `hold` to keep a reply stream open until it calls `release`, and `answer` to change the text.
let hold: Promise<void> | null = null;
let release: () => void = () => {};
let answer = ANSWER;

function gate() {
  hold = new Promise<void>((resolve) => {
    release = resolve;
  });
}

async function reply(route: Route) {
  const body = route.request().postDataJSON() as (typeof sent)[number];
  sent.push(body);
  if (hold) await hold;
  const failing = failFirst && sent.length === 1;
  const chunks = failing
    ? [frame(start), frame({ type: "msg.delta", message_id: REPLY, text: "A **loop** repeats " }), frame({ type: "msg.error", message_id: REPLY, code: "provider_error" })]
    : [
        frame(start),
        ...answer.map((text) => frame({ type: "msg.delta", message_id: REPLY, text })),
        frame({ type: "msg.done", message_id: REPLY }),
      ];
  return route.fulfill({ status: 200, contentType: "text/event-stream", headers: { ...cors(route), "cache-control": "no-cache" }, body: chunks.join("") });
}

async function stubs(page: Page) {
  sent = [];
  failFirst = false;
  hold = null;
  answer = ANSWER;
  const json = (route: Route, body: object) => route.fulfill({ json: body, headers: cors(route) });
  const options = (route: Route) => route.fulfill({ status: 204, headers: cors(route) });
  await page.route("**/v1/me", (route) => json(route, { id: "u1", email: "dana@example.test", email_confirmed: true, created_at: "2026-12-01T00:00:00Z" }));
  await page.route("**/v1/instance", (route) =>
    json(route, {
      mode: "self_host",
      oauth_providers: [],
      flags: { billing: false, budgets: false, byo_keys: false, demo: false, email: false, push: false, reminders: false, require_email_confirmation: false },
    }),
  );
  await page.route("**/v1/status", (route) => json(route, { breaker_open: false, resets_at: null }));
  await page.route("**/v1/topics/*/probe", (route) => json(route, { status: "preparing", ready_concepts: 0, probe: null }));
  await page.route(STREAM, sse);
  // The Conditionals concept already has a finished thread; Loops starts empty, so opening it asks for the first explanation.
  await page.route("**/v1/concepts/*/thread", (route) => {
    if (route.request().method() === "OPTIONS") return options(route);
    if (route.request().url().includes(`/v1/concepts/${OTHER}/`)) {
      const message = { id: "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa", role: "assistant", content: "Other thread text: an if picks a branch.", status: "complete", error_code: null, created_at: "2026-12-05T10:00:00Z" };
      return json(route, { id: OTHER_THREAD, concept_id: OTHER, messages: [message] });
    }
    return json(route, { id: THREAD, concept_id: LOOPS, messages: [] });
  });
  await page.route("**/v1/threads/*/messages", (route) => (route.request().method() === "OPTIONS" ? options(route) : reply(route)));
  await page.route(`**/v1/threads/${THREAD}`, (route) => json(route, { id: THREAD, concept_id: LOOPS, messages: [] }));
}

async function open(page: Page) {
  await stubs(page);
  await page.goto(`/topics/${TOPIC}`);
  await expect(page.getByTestId("path-chip")).toBeVisible();
}

test("a path chip opens the tutor, which streams a rich first explanation, and Esc returns focus", async ({ page }) => {
  await open(page);
  const chip = page.getByTestId("path-chip");
  await chip.click();
  const panel = page.getByTestId("tutor-panel");
  await expect(panel).toBeFocused();
  await expect(panel).toBeVisible();
  const box = await panel.boundingBox();
  expect(box?.width).toBeGreaterThanOrEqual(440);

  const messages = page.getByTestId("tutor-messages");
  await expect(messages).toHaveAttribute("aria-busy", "false");
  await expect(messages.locator("strong", { hasText: "loop" })).toBeVisible();
  await expect(messages.locator("math").first()).toBeAttached(); // KaTeX as MathML
  await expect(messages.locator("pre.shiki")).toBeVisible(); // Shiki
  await expect(messages.getByTestId("mermaid-figure").locator("svg")).toBeVisible();
  await expect(messages.getByText("Text version of this diagram")).toBeVisible();
  await expect(messages.getByText("AI-generated")).toHaveCount(1);
  expect(sent).toHaveLength(1);
  await expect(page.getByTestId("tutor-live")).toContainText("A **loop** repeats a block.");

  await page.keyboard.press("Escape");
  await expect(panel).toHaveCount(0);
  await expect(chip).toBeFocused();
});

test("clicking a node opens the tutor with the map still interactive, and Close returns focus to the node", async ({ page }) => {
  await open(page);
  const node = page.locator('.react-flow__node[data-id="loops"]');
  await node.click();
  await expect(page.getByTestId("tutor-panel")).toBeVisible();
  // The map is still there and clickable beside the panel.
  await expect(page.getByTestId("map-canvas")).toBeVisible();
  await page.getByRole("button", { name: "Close the tutor" }).click();
  await expect(page.getByTestId("tutor-panel")).toHaveCount(0);
  await expect(node).toBeFocused();
});

test("a provider error keeps the partial text and Retry continues the same message", async ({ page }) => {
  await stubs(page);
  failFirst = true;
  await page.goto(`/topics/${TOPIC}`);
  await page.getByTestId("path-chip").click();
  await expect(page.getByText("The tutor stopped. Retry.")).toBeVisible();
  await expect(page.getByTestId("tutor-messages")).toContainText("A loop repeats");
  await page.getByRole("button", { name: "Retry" }).click();
  await expect(page.getByText("The tutor stopped. Retry.")).toHaveCount(0);
  await expect(page.getByTestId("tutor-messages").locator("pre.shiki")).toBeVisible();
  expect(sent[1]).toEqual({ content: null, retry_message_id: REPLY });
});

test("Enter sends a message and Shift+Enter adds a line", async ({ page }) => {
  await open(page);
  await page.getByTestId("path-chip").click();
  await expect(page.getByTestId("tutor-messages")).toHaveAttribute("aria-busy", "false");
  const box = page.getByLabel("Message the tutor");
  await box.fill("why?");
  await box.press("Shift+Enter");
  await box.pressSequentially("really");
  await box.press("Enter");
  await expect.poll(() => sent.length).toBe(2);
  expect(sent[1]?.content).toBe("why?\nreally");
});

test("a node click opens the tutor with focus inside, and Esc returns focus to the node", async ({ page }) => {
  await open(page);
  const node = page.locator('.react-flow__node[data-id="loops"]');
  await node.click();
  const panel = page.getByTestId("tutor-panel");
  await expect(panel).toBeFocused();
  await expect(page.getByTestId("tutor-messages")).toHaveAttribute("aria-busy", "false");
  await page.keyboard.press("Escape");
  await expect(panel).toHaveCount(0);
  await expect(node).toBeFocused();
});

test("while a reply streams the region is busy, nothing more is sent, and the finished reply is announced once", async ({ page }) => {
  await stubs(page);
  gate();
  await page.goto(`/topics/${TOPIC}`);
  await page.getByTestId("path-chip").click();
  const messages = page.getByTestId("tutor-messages");
  const live = page.getByTestId("tutor-live");
  await expect(messages).toHaveAttribute("aria-busy", "true");
  await expect(live).toHaveText("");

  // The composer will not send while the reply streams, by Enter or by the button.
  const box = page.getByLabel("Message the tutor");
  await box.fill("hurry up");
  await expect(page.getByRole("button", { name: "Send" })).toBeDisabled();
  await box.press("Enter");
  expect(sent).toHaveLength(1);

  // Count every change to the live region from here on.
  await live.evaluate((el) => {
    const w = window as unknown as { __liveChanges: number };
    w.__liveChanges = 0;
    new MutationObserver((list) => {
      w.__liveChanges += list.length;
    }).observe(el, { childList: true, characterData: true, subtree: true });
  });
  release();
  await expect(messages).toHaveAttribute("aria-busy", "false");
  await expect(live).toContainText("A **loop** repeats a block.");
  await expect(messages.getByText("AI-generated")).toHaveCount(1);
  expect(sent).toHaveLength(1); // the blocked Enter sent nothing, and the typed text was kept
  await expect(page.getByRole("button", { name: "Send" })).toBeEnabled();
  expect(await page.evaluate(() => (window as unknown as { __liveChanges: number }).__liveChanges)).toBe(1);
  await expect(box).toHaveValue("hurry up");
});

test("the composer is off while the browser is offline and back when it reconnects", async ({ page, context }) => {
  await open(page);
  await page.getByTestId("path-chip").click();
  await expect(page.getByTestId("tutor-messages")).toHaveAttribute("aria-busy", "false");
  const box = page.getByLabel("Message the tutor");
  await expect(box).toBeEnabled();
  await context.setOffline(true);
  await expect(page.getByTestId("offline-banner")).toBeVisible();
  await expect(box).toBeDisabled();
  await expect(page.getByRole("button", { name: "Send" })).toBeDisabled();
  await context.setOffline(false);
  await expect(page.getByTestId("offline-banner")).toHaveCount(0);
  await expect(box).toBeEnabled();
});

test("another node swaps the thread and the old thread's text never shows in the new one", async ({ page }) => {
  await stubs(page);
  gate(); // Loops' first reply is still streaming when the learner moves on
  await page.goto(`/topics/${TOPIC}`);
  await page.getByTestId("path-chip").click();
  const panel = page.getByTestId("tutor-panel");
  await expect(panel).toHaveAttribute("aria-label", "Tutor: Loops");
  await expect(page.getByTestId("tutor-messages")).toHaveAttribute("aria-busy", "true");

  // The map is still interactive beside the panel.
  await page.locator('.react-flow__node[data-id="ifs"]').click();
  await expect(panel).toHaveAttribute("aria-label", "Tutor: Conditionals");
  const messages = page.getByTestId("tutor-messages");
  await expect(messages).toContainText("Other thread text: an if picks a branch.");
  await expect(messages).toHaveAttribute("aria-busy", "false");

  release(); // the old reply now finishes, into a thread nobody is looking at
  await expect.poll(() => sent.length).toBe(1);
  await page.waitForTimeout(500);
  await expect(messages).not.toContainText("repeats a block");
  await expect(page.getByTestId("tutor-live")).not.toContainText("loop");
  await expect(messages.getByTestId("tutor-message")).toHaveCount(1);
});

test("a diagram, math or code that cannot render shows its source with Couldn't render", async ({ page }) => {
  await stubs(page);
  answer = [
    "```mermaid\nthis is @@ not a diagram\n```\n\n",
    "Broken math:\n\n$$\n\\frac{1\n$$\n\n",
    "Fine text after.\n",
  ];
  await page.goto(`/topics/${TOPIC}`);
  await page.getByTestId("path-chip").click();
  const messages = page.getByTestId("tutor-messages");
  await expect(messages).toHaveAttribute("aria-busy", "false");
  const errors = messages.getByTestId("render-error");
  await expect(errors).toHaveCount(2);
  await expect(errors.first()).toContainText("this is @@ not a diagram");
  await expect(errors.first()).toContainText("Couldn't render");
  await expect(errors.nth(1)).toContainText("\\frac{1");
  await expect(errors.nth(1)).toContainText("Couldn't render");
  await expect(messages).toContainText("Fine text after.");
});

test("the panel has no axe violations", async ({ page }) => {
  await open(page);
  await page.getByTestId("path-chip").click();
  await expect(page.getByTestId("tutor-messages").locator("pre.shiki")).toBeVisible();
  await expect(page.getByTestId("mermaid-figure").locator("svg")).toBeVisible();
  const results = await new AxeBuilder({ page }).include('[data-testid="tutor-panel"]').analyze();
  expect(results.violations).toEqual([]);
});

test("on a phone the panel is a full-screen sheet with a back button", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 800 });
  await open(page);
  await page.getByTestId("path-chip").click();
  const panel = page.getByTestId("tutor-panel");
  await expect(panel).toBeVisible();
  const box = await panel.boundingBox();
  expect(box?.width).toBe(390);
  await page.getByRole("button", { name: "Back to the map" }).click();
  await expect(panel).toHaveCount(0);
});

test("the page makes no request outside the app and the API", async ({ page }) => {
  const outside: string[] = [];
  page.on("request", (request) => {
    const url = new URL(request.url());
    if (!["localhost", "127.0.0.1"].includes(url.hostname) && url.protocol.startsWith("http")) outside.push(request.url());
  });
  await open(page);
  await page.getByTestId("path-chip").click();
  await expect(page.getByTestId("mermaid-figure").locator("svg")).toBeVisible();
  expect(outside).toEqual([]);
});
