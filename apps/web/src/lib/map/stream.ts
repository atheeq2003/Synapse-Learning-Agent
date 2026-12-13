// Reads `GET /v1/topics/{id}/map/stream` and folds it into map state. The browser's EventSource
// reconnects on its own and resends `Last-Event-ID`, so a resume sends only what is new; the
// reducer drops anything it already holds.
import { useCallback, useEffect, useReducer, useRef, useState } from "react";

import { API_BASE_URL } from "@/lib/config";
import { EVENT_TYPES, type MapEdgeEvent, type MapNodeEvent, parseEvent } from "@/lib/map/events";
import { INITIAL_STATE, type MapState, reduce } from "@/lib/map/reducer";
import { CLOSED, type SourceFactory, browserSource } from "@/lib/map/source";

/** Consecutive failed attempts before the browser stops trying and the map is marked stopped. */
export const MAX_FAILED_ATTEMPTS = 5;

export type Connection = "connecting" | "open" | "reconnecting" | "unavailable";

export type { SourceFactory, StreamSource } from "@/lib/map/source";

export function streamUrl(topicId: string, baseUrl: string = API_BASE_URL): string {
  return `${baseUrl.replace(/\/$/, "")}/v1/topics/${encodeURIComponent(topicId)}/map/stream`;
}

export type MapStream = {
  state: MapState;
  connection: Connection;
  /** Start reading again from the beginning, after a retry started a new build. */
  restart: () => void;
  /** Add one child of an extension as it streams in (More depth); the map keeps its status. */
  add: (event: MapNodeEvent | MapEdgeEvent) => void;
};

export function useMapStream(topicId: string, createSource: SourceFactory = browserSource): MapStream {
  const [state, dispatch] = useReducer(reduce, INITIAL_STATE);
  const [connection, setConnection] = useState<Connection>("connecting");
  const [generation, setGeneration] = useState(0);
  const factory = useRef(createSource);
  useEffect(() => {
    factory.current = createSource;
  });

  useEffect(() => {
    const source = factory.current(streamUrl(topicId));
    let failures = 0;
    let finished = false;
    const finish = () => {
      finished = true;
      source.close();
    };

    source.onopen = () => {
      failures = 0;
      setConnection("open");
    };
    source.onerror = () => {
      if (finished) return;
      if (source.readyState === CLOSED) {
        // The server refused the stream (not yours, not found, not signed in): no resume.
        finish();
        setConnection("unavailable");
        return;
      }
      failures += 1;
      if (failures >= MAX_FAILED_ATTEMPTS) {
        finish();
        dispatch({ kind: "connection_lost" });
        return;
      }
      setConnection("reconnecting");
    };
    for (const type of EVENT_TYPES) {
      source.addEventListener(type, (message) => {
        const event = parseEvent(message.data);
        if (event === null) return;
        failures = 0;
        setConnection("open");
        // Frames from the stored map carry no SSE id.
        const snapshot = (message as { lastEventId?: string }).lastEventId === "";
        dispatch({ kind: "event", event, delivery: { snapshot } });
        if (event.type === "map.done" || event.type === "map.failed") finish();
      });
    }
    return () => {
      finished = true;
      source.close();
    };
  }, [topicId, generation]);

  const restart = useCallback(() => {
    dispatch({ kind: "restart" });
    setConnection("connecting");
    setGeneration((value) => value + 1);
  }, []);

  const add = useCallback((event: MapNodeEvent | MapEdgeEvent) => dispatch({ kind: "added", event }), []);
  return { state, connection, restart, add };
}
