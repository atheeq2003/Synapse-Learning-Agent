import type { Route } from "@playwright/test";

import { cors } from "./fixtures";

// Map stream frames shared by the map specs. A spec answers `/topics/{id}/map/stream` with
// `sse(route, body(frames))`; the page's behaviour is under test, not the model.

export const TOPIC = "11111111-1111-4111-8111-111111111111";
export const STREAM = `**/v1/topics/${TOPIC}/map/stream`;

export type Frame = { id?: string; event: object };

export function body(frames: Frame[], retryMs = 100): string {
  const lines = [`retry: ${retryMs}`, ""];
  for (const { id, event } of frames) {
    const type = (event as { type: string }).type;
    lines.push(...(id ? [`id: ${id}`] : []), `event: ${type}`, `data: ${JSON.stringify({ v: 1, ...event })}`, "");
  }
  return `${lines.join("\n")}\n`;
}

export function sse(route: Route, text: string) {
  return route.fulfill({
    status: 200,
    contentType: "text/event-stream",
    headers: cors(route, { "cache-control": "no-cache" }),
    body: text,
  });
}

/** A concept's id, as the API sends it (a UUID per concept). */
export const conceptId = (ref: string) => `00000000-0000-4000-8000-${ref.charCodeAt(0).toString(16).padStart(12, "0")}`;

export const node = (ref: string, depth: number): object => ({
  type: "map.node",
  ref,
  name: `Concept ${ref}`,
  description: `About ${ref}`,
  depth,
  concept_id: conceptId(ref),
});

export const edge = (src: string, dst: string): object => ({ type: "map.edge", src, dst, edge_type: "prerequisite_of" });

/**
 * A root with two prerequisites in a chain and one beside it. The path is c, a, b: c is the next
 * node to learn. Every concept is Unknown, so nothing is hidden.
 */
export function mapFrames(): Frame[] {
  return [
    { id: "1-0", event: node("root", 0) },
    { id: "2-0", event: node("a", 1) },
    { id: "3-0", event: node("b", 1) },
    { id: "4-0", event: node("c", 2) },
    { id: "5-0", event: edge("a", "root") },
    { id: "6-0", event: edge("b", "root") },
    { id: "7-0", event: edge("c", "a") },
    {
      event: {
        type: "map.states",
        nodes: ["root", "a", "b", "c"].map((ref) => ({
          ref,
          concept_id: conceptId(ref),
          state: "unknown",
          visible: true,
          revealable: false,
        })),
        known_hidden: 0,
      },
    },
    { event: { type: "map.path", order: ["c", "a", "b"] } },
    {
      id: "8-0",
      event: { type: "map.done", base_map_id: "22222222-2222-4222-8222-222222222222", nodes: 4, edges: 3, dropped_edges: [] },
    },
  ];
}
