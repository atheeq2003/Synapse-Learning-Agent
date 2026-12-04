// Reads `GET /v1/topics/{id}/map/stream` and folds it into map state. The browser's EventSource
// reconnects on its own and resends `Last-Event-ID`, so a resume sends only what is new; the
// reducer drops anything it already holds.
import { useCallback, useEffect, useReducer, useRef, useState } from "react";

import { API_BASE_URL } from "@/lib/config";
import { EVENT_TYPES, parseEvent } from "@/lib/map/events";
import { INITIAL_STATE, type MapState, reduce } from "@/lib/map/reducer";

/** Consecutive failed attempts before the browser stops trying and the map is marked stopped. */
export const MAX_FAILED_ATTEMPTS = 5;

export type Connection = "connecting" | "open" | "reconnecting" | "unavailable";

/** The part of `EventSource` this hook uses, so a test can stand in for it. */
export type StreamSource = {
  readyState: number;
  onopen: ((event: Event) => void) | null;
  onerror: ((event: Event) => void) | null;
  addEventListener(type: string, listener: (event: MessageEvent<string>) => void): void;
  close(): void;
};

export type SourceFactory = (url: string) => StreamSource;

const CLOSED = 2;

export function streamUrl(topicId: string, baseUrl: string = API_BASE_URL): string {
  return `${baseUrl.replace(/\/$/, "")}/v1/topics/${encodeURIComponent(topicId)}/map/stream`;
}

const browserSource: SourceFactory = (url) =>
  new EventSource(url, { withCredentials: true }) as unknown as StreamSource;

export type MapStream = {
  state: MapState;
  connection: Connection;
  /** Start reading again from the beginning, after a retry started a new build. */
  restart: () => void;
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

  return { state, connection, restart };
}
