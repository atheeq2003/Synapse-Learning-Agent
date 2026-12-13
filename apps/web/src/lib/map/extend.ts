// "More depth" below a concept: the request's depth, the stream's address, and what each frame of
// the extension's stream does to the map. Pure: no fetch and no DOM, so the rules are tested alone.
import { API_BASE_URL } from "@/lib/config";
import type { MapEdgeEvent, MapEvent, MapNodeEvent } from "@/lib/map/events";

/** The levels a press asks for: the instance's default. The API caps it. */
export const EXTEND_DEPTH = 2;

export function extendStreamUrl(
  topicId: string,
  extensionId: string,
  baseUrl: string = API_BASE_URL,
): string {
  const topic = encodeURIComponent(topicId);
  const extension = encodeURIComponent(extensionId);
  return `${baseUrl.replace(/\/$/, "")}/v1/topics/${topic}/extensions/${extension}/stream`;
}

/** What one frame of an extension's stream does to the map. */
export type ExtendFrame =
  | { kind: "add"; event: MapNodeEvent | MapEdgeEvent }
  | { kind: "done" }
  | { kind: "failed"; code: string }
  | { kind: "ignore" };

export function extendFrame(event: MapEvent): ExtendFrame {
  switch (event.type) {
    case "map.node":
    case "map.edge":
      return { kind: "add", event };
    case "map.done":
      return { kind: "done" };
    case "map.failed":
      return { kind: "failed", code: event.code };
    default:
      return { kind: "ignore" };
  }
}

const FAILED_TEXT: Record<string, string> = {
  budget_exceeded: "This needs more budget than you have left this month.",
  breaker_open: "The service has reached its spending limit for today.",
  lease_expired: "Going deeper stopped part way. Try again.",
};

/** The words for an extension that ended without its children. Never a model answer. */
export function extendFailedText(code: string): string {
  return FAILED_TEXT[code] ?? "Going deeper did not work this time. Try again in a moment.";
}
