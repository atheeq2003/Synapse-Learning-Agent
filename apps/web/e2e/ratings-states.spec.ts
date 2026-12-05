import AxeBuilder from "@axe-core/playwright";
import type { Page, Route } from "@playwright/test";

import { cors, expect, test } from "./fixtures";

// The states `ratings.spec.ts` leaves out: no controls on a streaming or failed reply,
// the request body, one announcement, failures (500, 429, 404), tab order, Esc, reduced motion and
// touch size. The API is stubbed, every call the page makes (the fixture fails any it does not).

const TOPIC = "11111111-1111-4111-8111-111111111111";
const LOOPS = "33333333-3333-4333-8333-333333333333";
const THREAD = "77777777-7777-4777-8777-777777777777";
const REPLY = "88888888-8888-4888-8888-888888888888";
const KEY = /^[0-9a-f-]{16,}$/;
const CONTENT = [
  "A loop repeats a block.",
  "```analogy:record-player\nA loop is a record player: the same groove, again and again.\n```",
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

type Body = { rating: string; block_id: string | null; idempotency_key: string };
let sent: { path: string; csrf: string | undefined; body: Body }[] = [];
// The answers the rating route gives, one per request; an empty list means success.
let answers: { status: number; headers?: Record<string, string>; code?: string }[] = [];

async function open(page: Page, api: { route: (path: string, h: (r: Route) => Promise<void> | void) => Promise<void> }, status: "complete" | "streaming" | "failed" = "complete", via: "chip" | "node" = "chip") {
  sent = [];
  answers = [];
  await api.route(`/topics/${TOPIC}/map/stream`, (route) => {
    const lines = ["retry: 100", ""];
    for (const { id, event } of MAP) lines.push(`id: ${id}`, `event: ${event.type}`, `data: ${JSON.stringify({ v: 1, ...event })}`, "");
    return route.fulfill({ status: 200, contentType: "text/event-stream", headers: cors(route, { "cache-control": "no-cache" }), body: `${lines.join("\n")}\n` });
  });
  const message = { id: REPLY, role: "assistant", content: CONTENT, status, error_code: status === "failed" ? "provider_error" : null, created_at: "2026-12-05T10:00:00Z" };
  await api.route("/concepts/*/thread", (route) =>
    route.request().method() === "POST" ? route.fulfill({ json: { id: THREAD, concept_id: LOOPS, messages: [message] }, headers: cors(route) }) : route.fallback(),
  );
  await api.route("/messages/*/rating", (route) => {
    const request = route.request();
    if (request.method() !== "POST") return route.fallback();
    const body = request.postDataJSON() as Body;
    sent.push({ path: new URL(request.url()).pathname, csrf: request.headers()["x-synapse-csrf"], body });
    const next = answers.shift();
    if (next) {
      return route.fulfill({
        status: next.status,
        contentType: "application/problem+json",
        headers: cors(route, next.headers),
        body: JSON.stringify({ code: next.code ?? "unknown", title: "No", status: next.status }),
      });
    }
    return route.fulfill({ json: { rating: body.rating, block_id: body.block_id }, headers: cors(route) });
  });
  await page.goto(`/topics/${TOPIC}`);
  if (via === "node") await page.locator('.react-flow__node[data-id="loops"]').click();
  else await page.getByTestId("path-chip").click();
  await expect(page.getByTestId("tutor-panel")).toBeVisible();
  await expect(page.getByTestId("tutor-message")).toHaveAttribute("data-status", status);
}

const helpful = (scope: ReturnType<Page["locator"]>) => scope.getByRole("button", { name: "Helpful", exact: true });
const notHelpful = (scope: ReturnType<Page["locator"]>) => scope.getByRole("button", { name: "Not helpful", exact: true });

test.describe("a reply that is not finished", () => {
  for (const status of ["streaming", "failed"] as const) {
    test(`a ${status} message has no rating controls, even on hover and focus`, async ({ page, api }) => {
      await open(page, api, status);
      const message = page.getByTestId("tutor-message");
      await message.hover();
      await message.focus();
      await expect(page.getByTestId("rating-message")).toHaveCount(0);
      await expect(page.getByTestId("rating-analogy")).toHaveCount(0);
      await expect(page.getByRole("button", { name: /^(Not )?helpful$/i })).toHaveCount(0);
    });
  }
});

test.describe("with a mouse and keyboard", () => {
  test.beforeEach(async ({ page, api }) => {
    await open(page, api);
    await expect(page.getByTestId("analogy-block")).toHaveCount(1);
  });

  test("hover and keyboard focus each reveal two named buttons, and nothing shows before", async ({ page }) => {
    const message = page.getByTestId("tutor-message");
    const controls = page.getByTestId("rating-message");
    await expect(controls).toHaveCSS("opacity", "0");

    await message.hover();
    await expect(controls).toHaveCSS("opacity", "1");
    await expect(helpful(controls)).toBeVisible();
    await expect(notHelpful(controls)).toBeVisible();
    await expect(controls.getByRole("group", { name: "Rate this explanation" })).toBeVisible();

    await page.mouse.move(0, 0);
    await expect(controls).toHaveCSS("opacity", "0");

    await helpful(controls).focus(); // keyboard focus moving into the message
    await expect(controls).toHaveCSS("opacity", "1");
    await expect(helpful(page.getByTestId("rating-analogy"))).toHaveAccessibleName("Helpful");
  });

  test("rating helpful sends id, rating, no block and a key; it shows pressed and is announced once", async ({ page }) => {
    const controls = page.getByTestId("rating-message");
    await page.getByTestId("tutor-message").hover();
    await helpful(controls).click();

    await expect(helpful(controls)).toHaveAttribute("aria-pressed", "true");
    await expect(notHelpful(controls)).toHaveAttribute("aria-pressed", "false");
    await expect(controls.getByRole("status")).toHaveText("Thanks, noted");
    expect(sent).toHaveLength(1);
    expect(sent[0]?.path).toBe(`/v1/messages/${REPLY}/rating`);
    expect(sent[0]?.body).toMatchObject({ rating: "helpful", block_id: null });
    expect(sent[0]?.body.idempotency_key).toMatch(KEY);
    expect(sent[0]?.csrf).not.toBeUndefined();

    // One live region with one confirmation, and clicking the pressed choice again sends nothing.
    await expect(page.getByText("Thanks, noted")).toHaveCount(1);
    await helpful(controls).click();
    await expect(page.getByText("Thanks, noted")).toHaveCount(1);
    expect(sent).toHaveLength(1);
  });

  test("the other option sends a new request with a new key and moves the pressed state", async ({ page }) => {
    const controls = page.getByTestId("rating-message");
    await page.getByTestId("tutor-message").hover();
    await helpful(controls).click();
    await expect(helpful(controls)).toHaveAttribute("aria-pressed", "true");
    await notHelpful(controls).click();
    await expect(notHelpful(controls)).toHaveAttribute("aria-pressed", "true");
    await expect(helpful(controls)).toHaveAttribute("aria-pressed", "false");
    expect(sent.map((s) => s.body.rating)).toEqual(["helpful", "not_helpful"]);
    expect(sent[0]?.body.idempotency_key).not.toBe(sent[1]?.body.idempotency_key);
  });

  test("an analogy has its own pair; rating it sends its block id and leaves the message unrated", async ({ page }) => {
    const analogy = page.getByTestId("analogy-block");
    const mine = page.getByTestId("rating-analogy");
    await expect(mine).toHaveCount(1);
    await analogy.hover();
    await expect(mine.getByRole("group", { name: "Rate this analogy" })).toBeVisible();
    await helpful(mine).click();
    await expect(mine.getByRole("status")).toHaveText("Thanks, noted");
    expect(sent[0]?.body).toMatchObject({ rating: "helpful", block_id: "record-player" });
    await expect(helpful(page.getByTestId("rating-message"))).toHaveAttribute("aria-pressed", "false");

    await page.getByTestId("tutor-message").hover();
    await notHelpful(page.getByTestId("rating-message")).click();
    await expect(page.getByTestId("rating-message").getByRole("status")).toHaveText("Thanks, noted");
    expect(sent[1]?.body).toMatchObject({ rating: "not_helpful", block_id: null });
    await expect(helpful(mine)).toHaveAttribute("aria-pressed", "true");
  });

  test("a 500 shows an error, keeps the earlier state, and the retry reuses its key", async ({ page }) => {
    const controls = page.getByTestId("rating-message");
    await page.getByTestId("tutor-message").hover();
    await helpful(controls).click();
    await expect(helpful(controls)).toHaveAttribute("aria-pressed", "true");

    answers = [{ status: 500 }];
    await notHelpful(controls).click();
    await expect(controls.getByRole("alert")).toHaveText(/Something went wrong/);
    await expect(helpful(controls)).toHaveAttribute("aria-pressed", "true"); // the earlier choice stays
    await expect(notHelpful(controls)).toHaveAttribute("aria-pressed", "false");
    await expect(notHelpful(controls)).toBeEnabled();

    await notHelpful(controls).click(); // retry
    await expect(notHelpful(controls)).toHaveAttribute("aria-pressed", "true");
    await expect(controls.getByRole("alert")).toHaveCount(0);
    await expect(controls.getByRole("status")).toHaveText("Thanks, noted");
    expect(sent).toHaveLength(3);
    expect(sent[2]?.body.idempotency_key).toBe(sent[1]?.body.idempotency_key);
  });

  test("a 429 says when to try again, keeps the state, and can be retried", async ({ page }) => {
    const controls = page.getByTestId("rating-message");
    answers = [{ status: 429, code: "rate_limited", headers: { "Retry-After": "7" } }];
    await page.getByTestId("tutor-message").hover();
    await helpful(controls).click();
    await expect(controls.getByRole("alert")).toHaveText("Too many attempts. Try again in 7 seconds.");
    await expect(helpful(controls)).toHaveAttribute("aria-pressed", "false");
    await expect(page.getByTestId("tutor-panel")).toBeVisible();

    await helpful(controls).click();
    await expect(helpful(controls)).toHaveAttribute("aria-pressed", "true");
    await expect(controls.getByRole("alert")).toHaveCount(0);
  });

  test("a 404 shows a message in place and the panel keeps working", async ({ page }) => {
    const controls = page.getByTestId("rating-message");
    answers = [{ status: 404, code: "not_found" }];
    await page.getByTestId("tutor-message").hover();
    await helpful(controls).click();
    const alert = controls.getByRole("alert");
    await expect(alert).toBeVisible();
    await expect(alert).not.toHaveText("");
    await expect(helpful(controls)).toHaveAttribute("aria-pressed", "false");
    await expect(page.getByTestId("tutor-panel")).toBeVisible();
    await expect(page.getByTestId("tutor-message")).toBeVisible();
    await expect(page.getByLabel(/message/i).first()).toBeEnabled(); // the composer still works
  });

  test("Tab reaches the message controls in reading order, and Esc closes the panel and returns to the node", async ({ page, api }) => {
    await page.goto("about:blank");
    await open(page, api, "complete", "node");
    const panel = page.getByTestId("tutor-panel");
    await panel.focus();
    const order: string[] = [];
    for (let presses = 0; presses < 12 && order.length < 4; presses += 1) {
      await page.keyboard.press("Tab");
      const name = await page.evaluate(() => {
        const el = document.activeElement;
        return el?.hasAttribute("aria-pressed") ? `${el.getAttribute("aria-label") ?? el.textContent?.trim()}|${el.closest('[data-testid^="rating-"]')?.getAttribute("data-testid")}` : null;
      });
      if (name) order.push(name);
    }
    // The analogy sits above the explanation's own controls in the page, so its pair comes first.
    expect(order).toEqual(["Helpful|rating-analogy", "Not helpful|rating-analogy", "Helpful|rating-message", "Not helpful|rating-message"]);

    await page.keyboard.press("Escape");
    await expect(panel).toHaveCount(0);
    await expect(page.locator('.react-flow__node[data-id="loops"]')).toBeFocused();
  });

  test("with reduced motion the controls appear with no transition", async ({ page }) => {
    await page.emulateMedia({ reducedMotion: "reduce" });
    const controls = page.getByTestId("rating-message");
    await expect(controls).toHaveCSS("transition-property", "none");
    await page.getByTestId("tutor-message").hover();
    await expect(controls).toHaveCSS("opacity", "1");
  });

  test("with motion allowed the fade is a real transition (so the check above means something)", async ({ page }) => {
    await page.emulateMedia({ reducedMotion: "no-preference" });
    await expect(page.getByTestId("rating-message")).toHaveCSS("transition-property", "opacity");
  });

  test("the open panel with the controls shown has no accessibility violations", async ({ page }) => {
    await page.getByTestId("tutor-message").hover();
    await helpful(page.getByTestId("rating-message")).focus();
    await expect(page.getByTestId("rating-message")).toHaveCSS("opacity", "1");
    await expect(page.getByTestId("rating-analogy")).toHaveCSS("opacity", "1");
    const results = await new AxeBuilder({ page }).include('[data-testid="tutor-panel"]').analyze();
    expect(results.violations).toEqual([]);
  });
});

test.describe("on a touch screen", () => {
  test.use({ hasTouch: true, isMobile: true });

  test.beforeEach(async ({ page, api }) => {
    await open(page, api);
  });

  test("both pairs are visible without hover, at least 24 by 24 px, and a tap rates", async ({ page }) => {
    for (const id of ["rating-message", "rating-analogy"]) {
      const controls = page.getByTestId(id);
      await expect(controls).toHaveCSS("opacity", "1");
      for (const button of [helpful(controls), notHelpful(controls)]) {
        const box = await button.boundingBox();
        expect(box?.width).toBeGreaterThanOrEqual(24);
        expect(box?.height).toBeGreaterThanOrEqual(24);
      }
    }
    const controls = page.getByTestId("rating-message");
    await helpful(controls).tap();
    await expect(helpful(controls)).toHaveAttribute("aria-pressed", "true");
    await expect(controls.getByRole("status")).toHaveText("Thanks, noted");
    expect(sent[0]?.body).toMatchObject({ rating: "helpful", block_id: null });
  });

  test("the panel with the controls shown has no accessibility violations", async ({ page }) => {
    const results = await new AxeBuilder({ page }).include('[data-testid="tutor-panel"]').analyze();
    expect(results.violations).toEqual([]);
  });
});
