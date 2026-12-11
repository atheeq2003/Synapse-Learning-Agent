import AxeBuilder from "@axe-core/playwright";
import type { Locator, Page, Route } from "@playwright/test";

import { type Api, type Handler, cors, expect, test } from "./fixtures";

// The API is stubbed (see fixtures.ts). A reply on the Loops thread builds on a concept the learner
// learned in another topic; the callout opens that thread at the message, and "Back" returns.

const TOPIC = "11111111-1111-4111-8111-111111111111";
const OTHER_TOPIC = "44444444-4444-4444-8444-444444444444";
const STREAM = `/topics/${TOPIC}/map/stream`;
const LOOPS = "33333333-3333-4333-8333-333333333333";
const OTHER = "55555555-5555-4555-8555-555555555556";
const THREAD = "77777777-7777-4777-8777-777777777777";
const OTHER_THREAD = "66666666-6666-4666-8666-666666666666";
const LEARNER = "99999999-9999-4999-8999-999999999999";
const REPLY = "88888888-8888-4888-8888-888888888888";
const LEARNED_MESSAGE = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa";
const CALLOUT_NAME = "Builds on: Conditionals";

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
        { ref: "ifs", concept_id: OTHER, state: "learned", visible: true, revealable: false },
      ],
      known_hidden: 0,
    },
  },
  { id: "5-0", event: { type: "map.path", order: ["loops"] } },
  { id: "6-0", event: { type: "map.done", base_map_id: "22222222-2222-4222-8222-222222222222", nodes: 3, edges: 1, dropped_edges: [] } },
];

const learnedReply = {
  id: LEARNED_MESSAGE,
  role: "assistant",
  content: "Other thread text: an if picks a branch.",
  status: "complete",
  error_code: null,
  created_at: "2026-12-05T10:00:00Z",
  relate: null,
};

const callout = {
  concept_id: OTHER,
  concept_name: "Conditionals",
  message_id: LEARNED_MESSAGE,
  topic_id: OTHER_TOPIC,
  topic_name: "Neural nets",
};

const learnerMessage = {
  id: LEARNER,
  role: "user",
  content: "Explain loops",
  status: "complete",
  error_code: null,
  created_at: "2026-12-05T09:59:00Z",
  relate: null,
};

/** The Loops thread with one tutor reply that carries `relate` (null for a plain reply). */
function threadWith(relate: unknown) {
  return {
    id: THREAD,
    concept_id: LOOPS,
    messages: [
      learnerMessage,
      {
        id: REPLY,
        role: "assistant",
        content: "A loop repeats a block, like the branch you already know, except it goes around again.",
        status: "complete",
        error_code: null,
        created_at: "2026-12-05T10:00:00Z",
        relate,
      },
    ],
  };
}

const loopsThread = threadWith(callout);

function sse(route: Route) {
  const lines = ["retry: 100", ""];
  for (const { id, event } of frames) {
    lines.push(`id: ${id}`, `event: ${event.type}`, `data: ${JSON.stringify({ v: 1, ...event })}`, "");
  }
  return route.fulfill({ status: 200, contentType: "text/event-stream", headers: { ...cors(route), "cache-control": "no-cache" }, body: `${lines.join("\n")}\n` });
}

const frame = (event: object) => `event: ${(event as { type: string }).type}\ndata: ${JSON.stringify({ v: 1, ...event })}\n\n`;

/** A `/v1` answer that refuses with a problem. The code is what a screen branches on. */
function refuse(status: number, code: string, headers: Record<string, string> = {}): Handler {
  return (route) => {
    if (route.request().method() === "OPTIONS") return route.fulfill({ status: 204, headers: cors(route) });
    return route.fulfill({
      status,
      contentType: "application/problem+json",
      headers: cors(route, headers),
      body: JSON.stringify({ type: "about:blank", title: code, status, code, detail: code }),
    });
  };
}

type Options = { thread?: unknown; feedback?: Handler; anchor?: Handler };

async function open(page: Page, api: Api, { thread = loopsThread, feedback, anchor }: Options = {}) {
  await api.route(STREAM, sse);
  await api.route("/concepts/*/thread", (route) => {
    if (route.request().method() !== "POST") return route.fallback();
    if (route.request().url().includes(OTHER)) {
      if (anchor) return anchor(route);
      return route.fulfill({ json: { id: OTHER_THREAD, concept_id: OTHER, messages: [learnedReply] }, headers: cors(route) });
    }
    return route.fulfill({ json: thread, headers: cors(route) });
  });
  if (feedback) await api.route(`/messages/${REPLY}/relate-feedback`, feedback);
  await page.goto(`/topics/${TOPIC}`);
  await page.getByTestId("path-chip").click();
  await expect(page.getByTestId("tutor-messages")).toHaveAttribute("aria-busy", "false");
}

/** Moves focus with Tab (or Shift+Tab) until `target` has it, the way a keyboard user gets there. */
async function reach(page: Page, target: Locator, key: "Tab" | "Shift+Tab" = "Tab", limit = 12) {
  for (let i = 0; i < limit; i += 1) {
    if (await target.evaluate((el) => el === document.activeElement)) return;
    await page.keyboard.press(key);
  }
  await expect(target).toBeFocused();
}

test("a callout opens the familiar thread at its message, names the other topic, and Back returns", async ({ page, api }) => {
  await open(page, api);
  const panel = page.getByTestId("tutor-panel");
  const messages = page.getByTestId("tutor-messages");
  await expect(messages.getByRole("button", { name: "Builds on: Conditionals" })).toBeVisible();

  await messages.getByRole("button", { name: "Builds on: Conditionals" }).click();

  await expect(panel.getByRole("heading", { name: "Conditionals" })).toBeVisible();
  await expect(page.getByTestId("tutor-anchor-topic")).toHaveText("in Neural nets");
  await expect(page.getByTestId("tutor-back-bar")).toContainText("Back to Loops");
  const target = messages.locator(`[data-message-id="${LEARNED_MESSAGE}"]`);
  await expect(target).toContainText("Other thread text");
  await expect(target).toHaveAttribute("data-highlighted", "true");
  await expect(target).toBeFocused();
  // the callout's own reply is no longer in view
  await expect(messages.getByText("A loop repeats a block")).toHaveCount(0);

  await page.getByTestId("tutor-back-bar").getByRole("button", { name: "Back to Loops" }).click();

  await expect(panel.getByRole("heading", { name: "Loops" })).toBeVisible();
  await expect(page.getByTestId("tutor-back-bar")).toHaveCount(0);
  await expect(page.getByTestId("tutor-anchor-topic")).toHaveCount(0);
  await expect(messages.getByRole("button", { name: "Builds on: Conditionals" })).toBeVisible();
});

test("an anchor in the topic the map is on opens without naming another topic", async ({ page, api }) => {
  await open(page, api, { thread: threadWith({ ...callout, topic_id: TOPIC, topic_name: "Python" }) });
  await page.getByTestId("tutor-messages").getByRole("button", { name: CALLOUT_NAME }).click();

  await expect(page.getByTestId("tutor-panel").getByRole("heading", { name: "Conditionals" })).toBeVisible();
  await expect(page.getByTestId("tutor-back-bar")).toContainText("Back to Loops");
  await expect(page.getByTestId("tutor-anchor-topic")).toHaveCount(0);
});

test("a reply without a relate plan has no callout and reads as a plain explanation", async ({ page, api }) => {
  await open(page, api, { thread: threadWith(null) });
  const messages = page.getByTestId("tutor-messages");
  await expect(messages.getByText("A loop repeats a block")).toBeVisible();
  await expect(messages.getByTestId("relate-callout")).toHaveCount(0);
  await expect(messages.getByRole("button", { name: /Builds on/ })).toHaveCount(0);
  await expect(page.getByTestId("tutor-back-bar")).toHaveCount(0);
});

test("a reply that streams with a relate plan shows its callout once the reply is stored", async ({ page, api }) => {
  let stored = false;
  // The stored reply is the streamed text, so the thread refresh shows the same words.
  const text = "A loop repeats a block, like the branch you already know.";
  await api.route(`/concepts/${LOOPS}/thread`, (route) => {
    if (route.request().method() !== "POST") return route.fallback();
    // A new thread: the tutor explains the concept without being asked, so the opening message streams.
    return route.fulfill({ json: { id: THREAD, concept_id: LOOPS, messages: [] }, headers: cors(route) });
  });
  await api.route(`/threads/${THREAD}/messages`, (route) => {
    if (route.request().method() === "OPTIONS") return route.fulfill({ status: 204, headers: cors(route) });
    stored = true;
    const body = [
      frame({ type: "msg.start", thread_id: THREAD, learner_message_id: LEARNER, message_id: REPLY }),
      frame({ type: "msg.relate", anchor_concept_id: OTHER, anchor_message_id: LEARNED_MESSAGE }),
      frame({ type: "msg.delta", message_id: REPLY, text }),
      frame({ type: "msg.done", message_id: REPLY }),
    ].join("");
    return route.fulfill({ status: 200, contentType: "text/event-stream", headers: { ...cors(route), "cache-control": "no-cache" }, body });
  });
  await api.route(`/threads/${THREAD}`, (route) => {
    if (route.request().method() !== "GET") return route.fallback();
    const messages = stored
      ? [learnerMessage, { ...loopsThread.messages[1], content: text, relate: callout }]
      : [];
    return route.fulfill({ json: { id: THREAD, concept_id: LOOPS, messages }, headers: cors(route) });
  });
  await api.route(STREAM, sse);
  await page.goto(`/topics/${TOPIC}`);
  await page.getByTestId("path-chip").click();

  const messages = page.getByTestId("tutor-messages");
  await expect(messages).toHaveAttribute("aria-busy", "false");
  await expect(messages.getByRole("button", { name: CALLOUT_NAME })).toBeVisible();
  await expect(messages.getByText("like the branch you already know")).toBeVisible();
  expect(stored).toBe(true);
});

test("not helpful stores the choice and hides the callout", async ({ page, api }) => {
  const sent: { idempotency_key?: string }[] = [];
  await open(page, api, {
    feedback: (route) => {
      if (route.request().method() === "OPTIONS") return route.fulfill({ status: 204, headers: cors(route) });
      sent.push(route.request().postDataJSON() as { idempotency_key?: string });
      return route.fulfill({ status: 204, headers: cors(route) });
    },
  });
  const messages = page.getByTestId("tutor-messages");
  await expect(messages.getByRole("button", { name: "Builds on: Conditionals" })).toBeVisible();

  await messages.getByTestId("relate-callout").getByRole("button", { name: "Not helpful" }).click();

  await expect(messages.getByRole("button", { name: "Builds on: Conditionals" })).toHaveCount(0);
  await expect(messages.locator(`[data-message-id="${REPLY}"]`)).toBeFocused();
  expect(sent).toHaveLength(1);
  expect(sent[0]?.idempotency_key?.length ?? 0).toBeGreaterThanOrEqual(8);
});

test("not helpful that fails keeps the callout, says why, and a retry sends the same key and hides it", async ({ page, api }) => {
  const keys: string[] = [];
  await open(page, api, {
    feedback: (route) => {
      if (route.request().method() === "OPTIONS") return route.fulfill({ status: 204, headers: cors(route) });
      keys.push((route.request().postDataJSON() as { idempotency_key: string }).idempotency_key);
      if (keys.length === 1) return refuse(500, "internal_error")(route);
      return route.fulfill({ status: 204, headers: cors(route) });
    },
  });
  const callout = page.getByTestId("relate-callout");
  await callout.getByRole("button", { name: "Not helpful" }).click();
  await expect(callout.getByRole("alert")).toHaveText("Something went wrong. Try again.");
  await expect(page.getByRole("button", { name: CALLOUT_NAME })).toBeVisible();

  await callout.getByRole("button", { name: "Not helpful" }).click();
  await expect(page.getByRole("button", { name: CALLOUT_NAME })).toHaveCount(0);
  expect(keys).toHaveLength(2);
  expect(keys[1]).toBe(keys[0]);
});

const FAILURES: { status: number; code: string; headers: Record<string, string>; text: string; toast: string | null }[] = [
  { status: 500, code: "internal_error", headers: {}, text: "Something went wrong. Try again.", toast: null },
  {
    status: 429,
    code: "rate_limited",
    headers: { "Retry-After": "7" },
    text: "Too many attempts. Try again in 7 seconds.",
    toast: "Too many requests. Try again in 7 s.",
  },
  { status: 404, code: "not_found", headers: {}, text: "Something went wrong. Try again.", toast: null },
];

for (const failure of FAILURES) {
  test(`not helpful answered ${failure.status} keeps the callout and says so`, async ({ page, api }) => {
    await open(page, api, { feedback: refuse(failure.status, failure.code, failure.headers) });
    const callout = page.getByTestId("relate-callout");
    await callout.getByRole("button", { name: "Not helpful" }).click();

    await expect(callout.getByRole("alert")).toHaveText(failure.text);
    await expect(callout.getByRole("button", { name: "Not helpful" })).toBeEnabled();
    await expect(page.getByRole("button", { name: CALLOUT_NAME })).toBeVisible();
    if (failure.toast !== null) {
      await expect(page.getByLabel("Notifications").getByText(failure.toast)).toBeVisible();
    }
  });
}

test("a familiar thread that cannot open says so, and Back still returns", async ({ page, api }) => {
  await open(page, api, { anchor: refuse(500, "internal_error") });
  await page.getByRole("button", { name: CALLOUT_NAME }).click();

  const panel = page.getByTestId("tutor-panel");
  await expect(panel.getByRole("alert")).toHaveText("The tutor could not open this concept. Close the panel and try again.");
  await expect(page.getByTestId("tutor-back-bar")).toContainText("Back to Loops");

  await page.getByTestId("tutor-back-bar").getByRole("button", { name: "Back to Loops" }).click();
  await expect(panel.getByRole("heading", { name: "Loops" })).toBeVisible();
  await expect(page.getByRole("button", { name: CALLOUT_NAME })).toBeVisible();
});

test("the callout works from the keyboard: open it, Back, and not helpful", async ({ page, api }) => {
  await open(page, api, { feedback: (route) => route.fulfill({ status: 204, headers: cors(route) }) });
  const panel = page.getByTestId("tutor-panel");
  const messages = page.getByTestId("tutor-messages");
  const callout = page.getByRole("button", { name: CALLOUT_NAME });

  await reach(page, callout);
  await page.keyboard.press("Enter");
  const target = messages.locator(`[data-message-id="${LEARNED_MESSAGE}"]`);
  await expect(target).toBeFocused();
  await expect(panel.getByRole("heading", { name: "Conditionals" })).toBeVisible();

  await reach(page, page.getByTestId("tutor-back-bar").getByRole("button", { name: "Back to Loops" }), "Shift+Tab");
  await page.keyboard.press("Enter");
  await expect(panel.getByRole("heading", { name: "Loops" })).toBeVisible();
  await expect(panel).toBeFocused();

  await reach(page, callout);
  await reach(page, messages.getByTestId("relate-callout").getByRole("button", { name: "Not helpful" }));
  await page.keyboard.press("Enter");
  await expect(callout).toHaveCount(0);
  await expect(messages.locator(`[data-message-id="${REPLY}"]`)).toBeFocused();
});

for (const scheme of ["light", "dark"] as const) {
  test(`the callout and the familiar thread have no axe violations in ${scheme} mode`, async ({ page, api }) => {
    await page.addInitScript((value) => window.localStorage.setItem("synapse-theme", value), scheme);
    await open(page, api);
    if (scheme === "dark") await expect(page.locator("html")).toHaveClass(/dark/);
    else await expect(page.locator("html")).not.toHaveClass(/dark/);

    const axe = async () => {
      // The rating row fades in on hover: scan once its transitions have finished, not mid-fade. Infinite
      // animations (the skeleton's pulse) never finish, so they are left out of the wait.
      await page.waitForFunction(() =>
        document
          .getAnimations()
          .every((a) => a.playState !== "running" || a.effect?.getComputedTiming().iterations === Infinity),
      );
      const results = await new AxeBuilder({ page }).include('[data-testid="tutor-panel"]').analyze();
      expect(results.violations.map((v) => `${v.id}: ${v.help}`)).toEqual([]);
    };
    await expect(page.getByTestId("relate-callout")).toBeVisible();
    await axe();

    await page.getByRole("button", { name: CALLOUT_NAME }).click();
    await expect(page.getByTestId("tutor-back-bar")).toBeVisible();
    await axe();
  });
}

test.describe("on a phone", () => {
  test.use({ viewport: { width: 390, height: 800 } });

  test("the callout is reachable in the full-screen sheet, Back returns, and nothing scrolls sideways", async ({ page, api }) => {
    await open(page, api);
    const panel = page.getByTestId("tutor-panel");
    const messages = page.getByTestId("tutor-messages");
    await expect(panel).toBeVisible();
    expect((await panel.boundingBox())?.width).toBe(390);

    const callout = messages.getByRole("button", { name: CALLOUT_NAME });
    await expect(callout).toBeInViewport();
    await expect(messages.getByTestId("relate-callout").getByRole("button", { name: "Not helpful" })).toBeInViewport();
    expect(await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth)).toBeLessThanOrEqual(0);

    await callout.click();
    await expect(panel.getByRole("heading", { name: "Conditionals" })).toBeVisible();
    await expect(page.getByTestId("tutor-back-bar")).toBeInViewport();
    await expect(messages.locator(`[data-message-id="${LEARNED_MESSAGE}"]`)).toBeVisible();
    expect(await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth)).toBeLessThanOrEqual(0);

    await page.getByTestId("tutor-back-bar").getByRole("button", { name: "Back to Loops" }).click();
    await expect(panel.getByRole("heading", { name: "Loops" })).toBeVisible();
    await expect(callout).toBeVisible();
  });
});
