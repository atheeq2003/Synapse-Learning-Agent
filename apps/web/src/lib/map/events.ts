// The map stream's event types come from the generated client; nothing here is hand-typed.
import type { components } from "@synapse/api-client";

type Schemas = components["schemas"];

export type MapNodeEvent = Schemas["MapNode"];
export type MapEdgeEvent = Schemas["MapEdge"];
export type MapProgressEvent = Schemas["MapProgress"];
export type MapStatesEvent = Schemas["MapStates"];
export type MapPathEvent = Schemas["MapPath"];
export type MapResetEvent = Schemas["MapReset"];
export type MapDoneEvent = Schemas["MapDone"];
export type MapFailedEvent = Schemas["MapFailed"];

export type MapEvent =
  | MapNodeEvent
  | MapEdgeEvent
  | MapProgressEvent
  | MapStatesEvent
  | MapPathEvent
  | MapResetEvent
  | MapDoneEvent
  | MapFailedEvent;

export type MapEventType = MapEvent["type"];

export const EVENT_TYPES = [
  "map.node",
  "map.edge",
  "map.progress",
  "map.states",
  "map.path",
  "map.reset",
  "map.done",
  "map.failed",
] as const satisfies readonly MapEventType[];

/** Why a map stopped: the API's failure codes, or the browser giving up on the connection. */
export type FailureReason = MapFailedEvent["code"] | "connection_lost";

/** Read one frame's `data`; anything that is not a known event of version 1 gives null. */
export function parseEvent(data: string): MapEvent | null {
  let value: unknown;
  try {
    value = JSON.parse(data);
  } catch {
    return null;
  }
  if (typeof value !== "object" || value === null) return null;
  const event = value as { type?: unknown; v?: unknown };
  if (event.v !== 1) return null;
  return (EVENT_TYPES as readonly unknown[]).includes(event.type) ? (value as MapEvent) : null;
}
