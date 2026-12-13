import { cors, expect, test } from "./fixtures";
import { STREAM, TOPIC, body, conceptId, edge, mapFrames, node, sse, type Frame } from "./map-stubs";

// "More depth" on a concept, with the API stubbed (see fixtures.ts). The children stream from the
// extension while its ring shows on the node; when the extension ends the map is read again and
// the children are on it.

const EXTENSION = "33333333-3333-4333-8333-333333333333";
const EXTENDED = `**/v1/topics/${TOPIC}/extensions/${EXTENSION}/stream`;
const BASE_MAP = "22222222-2222-4222-8222-222222222222";
const RING = { name: "Adding depth" };
const nodes = (page: import("@playwright/test").Page) => page.getByTestId("concept-node");

/** The map once the extension has added `d` one level below `c`, as the API reads it back. */
function extendedMap(): Frame[] {
  const refs = ["root", "a", "b", "c", "d"];
  return [
    { id: "1-0", event: node("root", 0) },
    { id: "2-0", event: node("a", 1) },
    { id: "3-0", event: node("b", 1) },
    { id: "4-0", event: node("c", 2) },
    { id: "5-0", event: node("d", 3) },
    { id: "6-0", event: edge("a", "root") },
    { id: "7-0", event: edge("b", "root") },
    { id: "8-0", event: edge("c", "a") },
    { id: "9-0", event: edge("d", "c") },
    {
      event: {
        type: "map.states",
        nodes: refs.map((ref) => ({
          ref,
          concept_id: conceptId(ref),
          state: "unknown",
          visible: true,
          revealable: false,
        })),
        known_hidden: 0,
      },
    },
    { event: { type: "map.path", order: ["d", "c", "a", "b"] } },
    { id: "10-0", event: { type: "map.done", base_map_id: BASE_MAP, nodes: 5, edges: 4, dropped_edges: [] } },
  ];
}

/** The extension's own stream: one child and its edge, then the end. */
function children(): Frame[] {
  return [
    { id: "1-0", event: node("d", 3) },
    { id: "2-0", event: edge("d", "c") },
    { id: "3-0", event: { type: "map.done", base_map_id: BASE_MAP, nodes: 1, edges: 1, dropped_edges: [] } },
  ];
}

test("More depth shows a ring on the node, streams the children, then reads the map again", async ({ page, api }) => {
  let mapReads = 0;
  await page.route(STREAM, (route) => {
    mapReads += 1;
    return sse(route, body(mapReads === 1 ? mapFrames() : extendedMap()));
  });

  let requests = 0;
  await api.route(`/topics/${TOPIC}/extensions`, (route) => {
    if (route.request().method() === "OPTIONS") return route.fulfill({ status: 204, headers: cors(route) });
    requests += 1;
    return route.fulfill({
      status: 202,
      json: { extension_id: EXTENSION, status: "running" },
      headers: cors(route),
    });
  });

  // The children wait until the test has seen the ring, so the running state is observable.
  let release!: () => void;
  const released = new Promise<void>((resolve) => {
    release = resolve;
  });
  await page.route(EXTENDED, async (route) => {
    await released;
    return sse(route, body(children()));
  });

  await page.goto(`/topics/${TOPIC}`);
  await nodes(page).filter({ hasText: "Concept a" }).click();
  await page.getByRole("button", { name: "More depth" }).click();

  await expect(page.getByRole("progressbar", RING)).toBeVisible();
  await expect(nodes(page).filter({ hasText: "Concept a" })).toHaveAttribute("aria-label", /adding depth/);
  expect(requests).toBe(1);

  release();
  await expect(nodes(page).filter({ hasText: "Concept d" })).toHaveCount(1);
  await expect(page.getByRole("progressbar", RING)).toHaveCount(0);
  await expect(page.getByTestId("map-toolbar")).toContainText("5 concepts");
  expect(mapReads).toBe(2); // the map is read again once the extension has ended
});

test("a refused More depth says why and leaves the map as it was", async ({ page, api }) => {
  await page.route(STREAM, (route) => sse(route, body(mapFrames())));
  await api.route(`/topics/${TOPIC}/extensions`, (route) => {
    if (route.request().method() === "OPTIONS") return route.fulfill({ status: 204, headers: cors(route) });
    return route.fulfill({
      status: 409,
      contentType: "application/problem+json",
      json: {
        type: "urn:synapse:problem:map_not_ready",
        title: "Conflict",
        status: 409,
        detail: "The map is still being built.",
        code: "map_not_ready",
        request_id: "req-1",
      },
      headers: cors(route),
    });
  });

  await page.goto(`/topics/${TOPIC}`);
  await nodes(page).filter({ hasText: "Concept a" }).click();
  await page.getByRole("button", { name: "More depth" }).click();

  await expect(page.getByRole("alert").filter({ hasText: "The map is still being built. Try again when it is ready." })).toBeVisible();
  await expect(page.getByRole("progressbar", RING)).toHaveCount(0);
  await expect(nodes(page)).toHaveCount(3);
});
