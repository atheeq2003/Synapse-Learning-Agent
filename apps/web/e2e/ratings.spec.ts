import AxeBuilder from "@axe-core/playwright";
import type { Page, Route } from "@playwright/test";

import { cors, expect, test } from "./fixtures";

// The API is stubbed, every call the page makes: the rating controls are under test, not the model.

const TOPIC = "11111111-1111-4111-8111-111111111111";
const LOOPS = "33333333-3333-4333-8333-333333333333";
const THREAD = "77777777-7777-4777-8777-777777777777";
const REPLY = "88888888-8888-4888-8888-888888888888";
const CONTENT = [
  "A loop repeats a block.",
  "```analogy:record-player\nA loop is a record player: the same groove, again and again.\n```",
  "```analogy:washer\nA loop is a washing machine cycle.\n```",
  "Try a loop of three steps.",
].join("\n\n");

const MAP = [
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
  { id: "6-0", event: { type: "map.done", base_map_id: "22222222-2222-4222-8222-222222222222", nodes: 2, edges: 1, dropped_edges: [] } },
];

type Sent = { path: string; body: { rating: string; block_id: string | null; idempotency_key: string } };
let sent: Sent[] = [];
// A test sets `fail` to a status to make the rating route refuse.
let fail: number | null = null;

test.beforeEach(async ({ page, api }) => {
  sent = [];
  fail = null;
  await api.route(`/topics/${TOPIC}/map/stream`, (route) => {
    const lines = ["retry: 100", ""];
    for (const { id, event } of MAP) lines.push(`id: ${id}`, `event: ${event.type}`, `data: ${JSON.stringify({ v: 1, ...event })}`, "");
    return route.fulfill({ status: 200, contentType: "text/event-stream", headers: cors(route, { "cache-control": "no-cache" }), body: `${lines.join("\n")}\n` });
  });
  const message = { id: REPLY, role: "assistant", content: CONTENT, status: "complete", error_code: null, created_at: "2026-12-05T10:00:00Z" };
  await api.route("/concepts/*/thread", (route) =>
    route.request().method() === "POST" ? route.fulfill({ json: { id: THREAD, concept_id: LOOPS, messages: [message] }, headers: cors(route) }) : route.fallback(),
  );
  await api.route("/messages/*/rating", async (route: Route) => {
    const request = route.request();
    if (request.method() !== "POST") return route.fallback();
    sent.push({ path: new URL(request.url()).pathname, body: request.postDataJSON() });
    if (fail !== null) {
      return route.fulfill({ status: fail, contentType: "application/problem+json", headers: cors(route), body: JSON.stringify({ code: "unknown", title: "No", status: fail }) });
    }
    const body = request.postDataJSON() as Sent["body"];
    return route.fulfill({ json: { rating: body.rating, block_id: body.block_id }, headers: cors(route) });
  });
  await page.goto(`/topics/${TOPIC}`);
  await page.getByTestId("path-chip").click();
  await expect(page.getByTestId("tutor-messages")).toHaveAttribute("aria-busy", "false");
  await expect(page.getByTestId("analogy-block")).toHaveCount(2);
});

const messageControls = (page: Page) => page.getByTestId("rating-message");
const firstAnalogy = (page: Page) => page.getByTestId("analogy-block").first();

test.describe("with a mouse and keyboard", () => {
  test("the controls appear on hover and on keyboard focus, and not before", async ({ page }) => {
    await expect(messageControls(page)).toHaveCSS("opacity", "0");
    await expect(page.getByTestId("rating-analogy").first()).toHaveCSS("opacity", "0");

    await firstAnalogy(page).hover();
    await expect(page.getByTestId("rating-analogy").first()).toHaveCSS("opacity", "1");

    await page.mouse.move(0, 0);
    await expect(page.getByTestId("rating-analogy").first()).toHaveCSS("opacity", "0");

    // Tab through the panel until a rating button has focus: the faded controls are in the tab order.
    await page.getByTestId("tutor-panel").focus();
    const focused = page.locator(":focus");
    for (let presses = 0; presses < 8 && !(await focused.getAttribute("aria-pressed")); presses += 1) {
      await page.keyboard.press("Tab");
    }
    await expect(focused).toHaveAccessibleName("Helpful");
    await expect(focused.locator("xpath=ancestor::*[@data-testid][1]")).toHaveCSS("opacity", "1");
  });

  test("rating the explanation and an analogy sends the right requests", async ({ page }) => {
    await page.getByTestId("tutor-messages").getByTestId("tutor-message").hover();
    await messageControls(page).getByRole("button", { name: "Helpful", exact: true }).click();
    await expect(messageControls(page).getByRole("status")).toHaveText("Thanks, noted");
    await expect(messageControls(page).getByRole("button", { name: "Helpful", exact: true })).toHaveAttribute("aria-pressed", "true");

    const analogy = firstAnalogy(page);
    await analogy.hover();
    await analogy.getByRole("button", { name: "Not helpful" }).click();
    await expect(analogy.getByRole("status")).toHaveText("Thanks, noted");

    expect(sent).toHaveLength(2);
    expect(sent[0]?.path).toBe(`/v1/messages/${REPLY}/rating`);
    expect(sent[0]?.body).toMatchObject({ rating: "helpful", block_id: null });
    expect(sent[1]?.path).toBe(`/v1/messages/${REPLY}/rating`);
    expect(sent[1]?.body).toMatchObject({ rating: "not_helpful", block_id: "record-player" });
    expect(sent[0]?.body.idempotency_key).not.toBe(sent[1]?.body.idempotency_key);
  });

  test("choosing the other option changes the rating", async ({ page }) => {
    const analogy = page.getByTestId("analogy-block").nth(1);
    await analogy.hover();
    await analogy.getByRole("button", { name: "Helpful", exact: true }).click();
    await expect(analogy.getByRole("button", { name: "Helpful", exact: true })).toHaveAttribute("aria-pressed", "true");
    await analogy.getByRole("button", { name: "Not helpful", exact: true }).click();
    await expect(analogy.getByRole("button", { name: "Not helpful", exact: true })).toHaveAttribute("aria-pressed", "true");
    await expect(analogy.getByRole("button", { name: "Helpful", exact: true })).toHaveAttribute("aria-pressed", "false");
    expect(sent.map((s) => [s.body.rating, s.body.block_id])).toEqual([
      ["helpful", "washer"],
      ["not_helpful", "washer"],
    ]);
  });

  test("a failure shows an error, keeps nothing pressed, and the learner can try again", async ({ page }) => {
    fail = 500;
    const controls = messageControls(page);
    await page.getByTestId("tutor-message").hover();
    await controls.getByRole("button", { name: "Helpful", exact: true }).click();
    await expect(controls.getByRole("alert")).toBeVisible();
    await expect(controls.getByRole("button", { name: "Helpful", exact: true })).toHaveAttribute("aria-pressed", "false");
    await expect(controls).toHaveCSS("opacity", "1"); // an error never fades away unseen
    fail = null;
    await controls.getByRole("button", { name: "Helpful", exact: true }).click();
    await expect(controls.getByRole("status")).toHaveText("Thanks, noted");
    await expect(controls.getByRole("alert")).toHaveCount(0);
  });

  test("the open panel with a rating shown has no accessibility violations", async ({ page }) => {
    await page.getByTestId("tutor-message").hover();
    await messageControls(page).getByRole("button", { name: "Not helpful", exact: true }).click();
    await expect(messageControls(page).getByRole("status")).toHaveText("Thanks, noted");
    await firstAnalogy(page).hover();
    const results = await new AxeBuilder({ page }).include('[data-testid="tutor-panel"]').analyze();
    expect(results.violations).toEqual([]);
  });
});

test.describe("on a touch screen", () => {
  test.use({ hasTouch: true, isMobile: true });

  test("the controls are always there, without hover", async ({ page }) => {
    await expect(messageControls(page)).toHaveCSS("opacity", "1");
    await expect(page.getByTestId("rating-analogy").first()).toHaveCSS("opacity", "1");
    const box = await messageControls(page).getByRole("button", { name: "Helpful", exact: true }).boundingBox();
    expect(box?.height).toBeGreaterThanOrEqual(44);
    await messageControls(page).getByRole("button", { name: "Not helpful", exact: true }).tap();
    await expect(messageControls(page).getByRole("status")).toHaveText("Thanks, noted");
    expect(sent[0]?.body).toMatchObject({ rating: "not_helpful", block_id: null });
  });
});
