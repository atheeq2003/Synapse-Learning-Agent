import { expect, type Page, type Route, test } from "@playwright/test";

// The API is stubbed, stream included: the page's behaviour is under test, not the model. A
// fixture body is a finished SSE response; the browser reconnects when it ends without map.done,
// which is how the reconnect and resume cases are driven.

const TOPIC = "11111111-1111-4111-8111-111111111111";
const STREAM = `**/v1/topics/${TOPIC}/map/stream`;

type Frame = { id?: string; event: object };

function body(frames: Frame[], retryMs = 100): string {
  const lines = [`retry: ${retryMs}`, ""];
  for (const { id, event } of frames) {
    const type = (event as { type: string }).type;
    lines.push(...(id ? [`id: ${id}`] : []), `event: ${type}`, `data: ${JSON.stringify({ v: 1, ...event })}`, "");
  }
  return `${lines.join("\n")}\n`;
}

const node = (ref: string, depth = 1): object => ({
  type: "map.node",
  ref,
  name: ref === "root" ? "Neural networks" : `Concept ${ref}`,
  description: `About ${ref}`,
  depth,
});
const edge = (src: string, dst = "root"): object => ({ type: "map.edge", src, dst, edge_type: "prerequisite_of" });
const done = (nodes: number): object => ({
  type: "map.done",
  base_map_id: "22222222-2222-4222-8222-222222222222",
  nodes,
  edges: nodes - 1,
  dropped_edges: [],
});
const failed: object = { type: "map.failed", code: "generation_failed" };

function sse(route: Route, text: string, status = 200) {
  const origin = route.request().headers().origin ?? "*";
  return route.fulfill({
    status,
    contentType: "text/event-stream",
    headers: {
      "access-control-allow-origin": origin,
      "access-control-allow-credentials": "true",
      "cache-control": "no-cache",
    },
    body: text,
  });
}

async function signedInStubs(page: Page) {
  await page.route("**/v1/me", (route) =>
    route.fulfill({
      json: { id: "u1", email: "dana@example.test", email_confirmed: true, created_at: "2026-12-01T00:00:00Z" },
    }),
  );
  await page.route("**/v1/instance", (route) =>
    route.fulfill({
      json: {
        mode: "self_host",
        oauth_providers: [],
        flags: {
          billing: false, budgets: false, byo_keys: false, demo: false, email: false,
          push: false, reminders: false, require_email_confirmation: false,
        },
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
}

const nodes = (page: Page) => page.getByTestId("concept-node");

test.beforeEach(async ({ page }) => {
  await signedInStubs(page);
});

test("a live build grows the map, then settles with Map ready", async ({ page }) => {
  await page.route(STREAM, (route) =>
    sse(
      route,
      body([
        { id: "1-0", event: node("root", 0) },
        { id: "2-0", event: node("a") },
        { id: "3-0", event: node("b") },
        { id: "4-0", event: edge("a") },
        { id: "5-0", event: edge("b") },
        { id: "6-0", event: done(3) },
      ]),
    ),
  );
  await page.goto(`/topics/${TOPIC}`);

  await expect(page.getByRole("heading", { name: "Neural networks" })).toBeVisible();
  await expect(nodes(page)).toHaveCount(2);
  await expect(page.getByTestId("root-node")).toHaveAttribute("aria-label", "Neural networks, topic");
  await expect(nodes(page).first()).toHaveAttribute("aria-label", /, Unknown$/);
  await expect(page.getByTestId("map-toolbar")).toContainText("3 concepts");
  await expect(page.getByTestId("path-skeleton")).toHaveCount(0);
  await expect(page.getByTestId("map-live")).toHaveText("Map ready.");
});

test("the toolbar says Building map while nodes arrive and the path rail is a skeleton", async ({ page }) => {
  // No terminal frame: the stream stays in the building state.
  await page.route(STREAM, (route) =>
    sse(route, body([{ id: "1-0", event: node("root", 0) }, { id: "2-0", event: node("a") }], 60_000)),
  );
  await page.goto(`/topics/${TOPIC}`);
  await expect(page.getByTestId("map-toolbar")).toContainText("Building map · 2 concepts so far");
  await expect(page.getByTestId("path-skeleton")).toBeVisible();
});

test("a dropped stream shows Reconnecting…, keeps its nodes and adds only the new ones", async ({ page }) => {
  let calls = 0;
  await page.route(STREAM, async (route) => {
    calls += 1;
    if (calls === 1) {
      return sse(route, body([{ id: "1-0", event: node("root", 0) }, { id: "2-0", event: node("a") }], 400));
    }
    if (calls === 2) return route.abort("connectionreset");
    // The resume repeats a node it already sent: it must not be added twice.
    return sse(
      route,
      body([{ id: "2-0", event: node("a") }, { id: "3-0", event: node("b") }, { id: "4-0", event: done(3) }]),
    );
  });
  await page.goto(`/topics/${TOPIC}`);

  await expect(page.getByText("Reconnecting…")).toBeVisible();
  await expect(nodes(page)).toHaveCount(1); // shown nodes stay
  await expect(page.getByTestId("map-toolbar")).toContainText("3 concepts");
  await expect(nodes(page)).toHaveCount(2);
});

test("map.failed marks the nodes incomplete and Retry starts the build again", async ({ page }) => {
  let streams = 0;
  await page.route(STREAM, (route) => {
    streams += 1;
    return sse(
      route,
      streams === 1
        ? body([{ id: "1-0", event: node("root", 0) }, { id: "2-0", event: node("a") }, { id: "3-0", event: failed }])
        : body([{ id: "1-0", event: node("root", 0) }, { id: "2-0", event: node("a") }, { id: "3-0", event: done(2) }]),
    );
  });
  const retries: string[] = [];
  await page.route(`**/v1/topics/${TOPIC}/map/retry`, (route) => {
    retries.push(route.request().method());
    return route.fulfill({
      json: { topic_id: TOPIC, status: "resolved", concept_id: null, name: null, senses: [], map_status: "started" },
    });
  });
  await page.goto(`/topics/${TOPIC}`);

  await expect(page.getByTestId("map-toolbar")).toContainText("The map stopped building.");
  await expect(page.getByTestId("concept-node").first()).toHaveAttribute("data-incomplete", "true");
  await page.getByRole("button", { name: "Retry" }).click();

  await expect(page.getByTestId("map-toolbar")).toContainText("2 concepts");
  await expect(page.getByTestId("concept-node").first()).not.toHaveAttribute("data-incomplete", "true");
  expect(retries).toEqual(["POST"]);
});

test("a refused retry shows why and keeps the failed map", async ({ page }) => {
  await page.route(STREAM, (route) => sse(route, body([{ id: "1-0", event: node("root", 0) }, { id: "2-0", event: failed }])));
  await page.route(`**/v1/topics/${TOPIC}/map/retry`, (route) =>
    route.fulfill({ status: 503, contentType: "application/problem+json", json: { code: "breaker_open", title: "x", status: 503 } }),
  );
  await page.goto(`/topics/${TOPIC}`);
  await page.getByRole("button", { name: "Retry" }).click();
  await expect(page.getByRole("alert").filter({ hasText: "spending limit" })).toBeVisible();
  await expect(page.getByRole("button", { name: "Retry" })).toBeEnabled();
});

test("a cached map enters with no Building label", async ({ page }) => {
  await page.route(STREAM, (route) =>
    sse(route, body([{ event: node("root", 0) }, { event: node("a") }, { event: edge("a") }, { event: done(2) }])),
  );
  await page.goto(`/topics/${TOPIC}`);
  await expect(page.getByTestId("map-toolbar")).toHaveText(/^2 concepts$/);
  await expect(page.getByText("Building map")).toHaveCount(0);
});

test("a topic that is not yours explains and links back", async ({ page }) => {
  await page.route(STREAM, (route) => route.fulfill({ status: 404, contentType: "application/problem+json", json: { code: "not_found" }, headers: { "access-control-allow-origin": route.request().headers().origin ?? "*", "access-control-allow-credentials": "true" } }));
  await page.goto(`/topics/${TOPIC}`);
  await expect(page.getByRole("alert").filter({ hasText: "could not be opened" })).toBeVisible();
  await expect(page.getByRole("link", { name: "Back to the dashboard" })).toBeVisible();
});

test.describe("motion", () => {
  const animation = (page: Page) =>
    nodes(page).first().evaluate((el) => getComputedStyle(el).animationName);

  test("a node scales in", async ({ page }) => {
    await page.emulateMedia({ reducedMotion: "no-preference" });
    await page.route(STREAM, (route) => sse(route, body([{ id: "1-0", event: node("root", 0) }, { id: "2-0", event: node("a") }, { id: "3-0", event: done(2) }])));
    await page.goto(`/topics/${TOPIC}`);
    await expect(nodes(page)).toHaveCount(1);
    expect(await animation(page)).toBe("map-node-in");
  });

  test("reduced motion shows nodes without scale or draw", async ({ page }) => {
    await page.emulateMedia({ reducedMotion: "reduce" });
    await page.route(STREAM, (route) => sse(route, body([{ id: "1-0", event: node("root", 0) }, { id: "2-0", event: node("a") }, { id: "3-0", event: edge("a") }, { id: "4-0", event: done(2) }])));
    await page.goto(`/topics/${TOPIC}`);
    await expect(nodes(page)).toHaveCount(1);
    expect(await animation(page)).toBe("none");
    const edgeAnimation = await page.locator(".map-edge-draw").first().evaluate((el) => getComputedStyle(el).animationName);
    expect(edgeAnimation).toBe("none");
  });
});

test.describe("re-centering", () => {
  async function openAndPan(page: Page) {
    await page.route(STREAM, (route) =>
      sse(route, body([{ id: "1-0", event: node("root", 0) }, { id: "2-0", event: node("a") }, { id: "3-0", event: edge("a") }, { id: "4-0", event: done(2) }])),
    );
    await page.goto(`/topics/${TOPIC}`);
    await expect(nodes(page)).toHaveCount(1);
    await expect(page.getByRole("button", { name: "Re-center" })).toHaveCount(0);

    const box = (await page.getByTestId("map-canvas").boundingBox())!;
    await page.mouse.move(box.x + 40, box.y + 40);
    await page.mouse.down();
    await page.mouse.move(box.x + 140, box.y + 100, { steps: 8 });
    await page.mouse.up();
  }

  test("Re-center appears after a pan and goes away when clicked", async ({ page }) => {
    await openAndPan(page);
    const button = page.getByRole("button", { name: "Re-center" });
    await expect(button).toBeVisible();
    await button.click();
    await expect(button).toHaveCount(0);
  });

  test("pressing F re-fits the map like Re-center", async ({ page }) => {
    await openAndPan(page);
    await expect(page.getByRole("button", { name: "Re-center" })).toBeVisible();
    await page.keyboard.press("f");
    await expect(page.getByRole("button", { name: "Re-center" })).toHaveCount(0);
  });
});

test("a concept's description is available on hover as its tooltip", async ({ page }) => {
  await page.route(STREAM, (route) => sse(route, body([{ id: "1-0", event: node("root", 0) }, { id: "2-0", event: node("a") }, { id: "3-0", event: done(2) }])));
  await page.goto(`/topics/${TOPIC}`);
  await expect(nodes(page)).toHaveCount(1);
  await expect(nodes(page).locator(".map-node-label")).toHaveAttribute("title", "About a");
});

function bigMap(count: number): Frame[] {
  const frames: Frame[] = [{ id: "1-0", event: node("root", 0) }];
  for (let i = 1; i < count; i++) {
    // A tree: each node leads into an earlier one, three levels deep from the root.
    const parent = i <= 8 ? "root" : `n${Math.ceil(i / 3)}`;
    frames.push({ id: `${i + 1}-0`, event: node(`n${i}`, i <= 8 ? 1 : 2) });
    frames.push({ id: `${i + 1}-1`, event: edge(`n${i}`, parent) });
  }
  frames.push({ id: "z-0", event: done(count) });
  return frames;
}

test("80 nodes: no minimap; 150 nodes: minimap, and the map stays smooth", async ({ page }) => {
  await page.route(STREAM, (route) => sse(route, body(bigMap(80))));
  await page.goto(`/topics/${TOPIC}`);
  await expect(page.getByTestId("map-toolbar")).toContainText("80 concepts");
  await expect(page.locator(".react-flow__minimap")).toHaveCount(0);

  await page.unroute(STREAM);
  await page.route(STREAM, (route) => sse(route, body(bigMap(150))));
  const started = Date.now();
  await page.goto(`/topics/${TOPIC}`);
  await expect(page.getByTestId("map-toolbar")).toContainText("150 concepts");
  await expect(page.locator(".react-flow__minimap")).toBeVisible();
  await expect(nodes(page).first()).toBeVisible();
  expect(Date.now() - started).toBeLessThan(8000);

  // Pan and zoom the canvas while sampling frame gaps: none may freeze the page for long.
  await page.evaluate(() => {
    const w = window as unknown as { __gaps: number[] };
    w.__gaps = [];
    let last = performance.now();
    const tick = (now: number) => {
      w.__gaps.push(now - last);
      last = now;
      requestAnimationFrame(tick);
    };
    requestAnimationFrame(tick);
  });
  const box = (await page.getByTestId("map-canvas").boundingBox())!;
  await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2);
  for (let i = 0; i < 12; i++) {
    await page.mouse.wheel(0, i % 2 ? 120 : -120);
    await page.waitForTimeout(40);
  }
  await page.mouse.down();
  await page.mouse.move(box.x + 120, box.y + 80, { steps: 12 });
  await page.mouse.up();
  const gaps = await page.evaluate(() => (window as unknown as { __gaps: number[] }).__gaps);
  expect(Math.max(...gaps)).toBeLessThan(400);

  // Panning stopped auto-fit: Re-center is offered.
  await expect(page.getByRole("button", { name: "Re-center" })).toBeVisible();
});

// The API sends `map.states` and `map.path` before `map.done`; the page renders them.
const states = (items: [string, "unknown" | "known", boolean][], knownHidden: number): object => ({
  type: "map.states",
  nodes: items.map(([ref, state, visible]) => ({ ref, state, visible, revealable: state === "known" && !visible })),
  known_hidden: knownHidden,
});
const path = (order: string[]): object => ({ type: "map.path", order });

function personalMap(order: string[], hidden: number) {
  return body([
    { id: "1-0", event: node("root", 0) },
    { id: "2-0", event: node("a") },
    { id: "3-0", event: node("b") },
    { id: "4-0", event: node("k", 2) },
    { id: "5-0", event: edge("a") },
    { id: "6-0", event: edge("b") },
    { id: "7-0", event: edge("k", "a") },
    {
      event: states(
        [
          ["root", "unknown", true],
          ["a", "unknown", order.includes("a")],
          ["b", "unknown", order.includes("b")],
          ["k", "known", false],
        ],
        hidden,
      ),
    },
    { event: path(order) },
    { id: "8-0", event: done(4) },
  ]);
}

test("known concepts are hidden, the path rail starts at Start here and a chip pans to its node", async ({ page }) => {
  await page.route(STREAM, (route) => sse(route, personalMap(["a", "b"], 1)));
  await page.goto(`/topics/${TOPIC}`);

  await expect(nodes(page)).toHaveCount(2); // k is hidden
  await expect(page.getByTestId("path-rail")).toBeVisible();
  await expect(page.getByTestId("path-chip")).toHaveText(["Concept a", "Concept b"]);
  await expect(page.getByTestId("start-here")).toHaveCount(1);
  await expect(page.getByTestId("path-skeleton")).toHaveCount(0);
  await expect(page.getByTestId("path-ring")).toHaveCount(2); // the path nodes only
  await expect(page.locator('[data-testid="path-ring"][data-next]')).toHaveCount(1); // the first

  await page.getByTestId("path-chip").nth(1).click();
  await expect(page.getByRole("button", { name: "Re-center" })).toBeVisible();
});

test("Reveal shows the known concept faded and is remembered after a reload", async ({ page }) => {
  await page.route(STREAM, (route) => sse(route, personalMap(["a", "b"], 1)));
  await page.goto(`/topics/${TOPIC}`);

  await page.getByRole("button", { name: "1 known concept hidden · Reveal" }).click();
  await expect(nodes(page)).toHaveCount(3);
  await expect(page.locator('[data-knowledge="known"]')).toHaveClass(/opacity-40/);

  await page.reload();
  await expect(page.getByRole("button", { name: "1 known concept shown · Hide" })).toBeVisible();
  await expect(nodes(page)).toHaveCount(3);
});

test("an empty path says Everything known and offers to reveal", async ({ page }) => {
  await page.route(STREAM, (route) => sse(route, personalMap([], 3)));
  await page.goto(`/topics/${TOPIC}`);

  await expect(page.getByTestId("everything-known")).toContainText("You already know every prerequisite here.");
  await expect(page.getByTestId("path-rail")).toHaveCount(0);
  await page.getByRole("button", { name: "Reveal known concepts" }).click();
  await expect(page.getByTestId("everything-known").getByRole("button", { name: "Reveal known concepts" })).toHaveCount(0);
});

test("the topic root opens a summary", async ({ page }) => {
  await page.route(STREAM, (route) => sse(route, personalMap(["a", "b"], 1)));
  await page.goto(`/topics/${TOPIC}`);
  await page.getByRole("button", { name: "Neural networks, open topic summary" }).click();
  await expect(page.getByTestId("topic-summary")).toContainText("2 concepts");
});

test("Reveal leaves a known concept hidden when the API does not mark it revealable", async ({ page }) => {
  const stream = body([
    { id: "1-0", event: node("root", 0) },
    { id: "2-0", event: node("a") },
    { id: "3-0", event: node("k", 2) },
    { id: "4-0", event: edge("a") },
    { id: "5-0", event: edge("k", "a") },
    {
      event: {
        type: "map.states",
        nodes: [
          { ref: "root", state: "unknown", visible: true, revealable: false },
          { ref: "a", state: "unknown", visible: true, revealable: false },
          { ref: "k", state: "known", visible: false, revealable: false },
        ],
        known_hidden: 0,
      },
    },
    { event: path(["a"]) },
    { id: "6-0", event: done(3) },
  ]);
  await page.route(STREAM, (route) => sse(route, stream));
  await page.goto(`/topics/${TOPIC}`);

  await expect(nodes(page)).toHaveCount(1);
  await expect(page.getByRole("button", { name: /known concept/ })).toHaveCount(0); // nothing to reveal
});

test("the topic summary counts the known concepts the API reports", async ({ page }) => {
  await page.route(STREAM, (route) => sse(route, personalMap(["a", "b"], 1)));
  await page.goto(`/topics/${TOPIC}`);
  await page.getByRole("button", { name: "Neural networks, open topic summary" }).click();
  const summary = page.getByTestId("topic-summary");
  await expect(summary.locator("dt:has-text('Known') + dd")).toHaveText("1");
  await expect(summary.locator("dt:has-text('To learn') + dd")).toHaveText("2");
});
