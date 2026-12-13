"use client";

// "More depth" on a concept: asks the API, then follows that one extension's stream and adds its
// children to the map as they arrive. When the extension ends, the page reloads the map so the
// learner's view (states, path, depth) comes from the API, never from this hook.
import { useCallback, useEffect, useRef, useState } from "react";

import { api } from "@/lib/api";
import { EVENT_TYPES, type MapEdgeEvent, type MapNodeEvent, parseEvent } from "@/lib/map/events";
import { EXTEND_DEPTH, extendFailedText, extendFrame, extendStreamUrl } from "@/lib/map/extend";
import { failureText } from "@/lib/messages";
import { CLOSED, type SourceFactory, type StreamSource, browserSource } from "@/lib/map/source";

export type MoreDepth = {
  /** Concepts (refs) whose extension is running: their progress ring shows. */
  extending: ReadonlySet<string>;
  /** Why the last press did not add levels, in words for the page. Null when it did or none. */
  failure: string | null;
  /** Ask for more depth below the concept `ref` (`conceptId` is its shared concept id). */
  start: (ref: string, conceptId: string) => void;
};

export function useMoreDepth(
  topicId: string,
  add: (event: MapNodeEvent | MapEdgeEvent) => void,
  onDone: () => void,
  createSource: SourceFactory = browserSource,
): MoreDepth {
  const [extending, setExtending] = useState<ReadonlySet<string>>(() => new Set());
  const [failure, setFailure] = useState<string | null>(null);
  const open = useRef(new Map<string, StreamSource>());
  // False once the page has gone: a request answered after that must not open a stream.
  const mounted = useRef(true);
  // Latest callbacks, so a stream that outlives a render still calls the current ones.
  const latest = useRef({ add, onDone, createSource });
  useEffect(() => {
    latest.current = { add, onDone, createSource };
  });
  useEffect(() => {
    const sources = open.current;
    mounted.current = true;
    return () => {
      mounted.current = false;
      for (const source of sources.values()) source.close();
      sources.clear();
    };
  }, []);

  const finish = useCallback((ref: string) => {
    open.current.get(ref)?.close();
    open.current.delete(ref);
    setExtending((current) => {
      const next = new Set(current);
      next.delete(ref);
      return next;
    });
  }, []);

  const start = useCallback(
    (ref: string, conceptId: string) => {
      if (open.current.has(ref)) return;
      setFailure(null);
      setExtending((current) => new Set(current).add(ref));
      // Placeholder until the stream opens, so a second press on the same node is ignored.
      open.current.set(ref, { readyState: 0, onopen: null, onerror: null, addEventListener() {}, close() {} });
      void api()
        .startDepth(topicId, conceptId, EXTEND_DEPTH)
        .then((result) => {
          if (!mounted.current) return;
          if (!result.ok) {
            finish(ref);
            setFailure(failureText(result));
            return;
          }
          if (result.data.status === "done") {
            finish(ref);
            latest.current.onDone();
            return;
          }
          const source = latest.current.createSource(extendStreamUrl(topicId, result.data.extension_id));
          open.current.set(ref, source);
          for (const type of EVENT_TYPES) {
            source.addEventListener(type, (message) => {
              const event = parseEvent(message.data);
              if (event === null) return;
              const frame = extendFrame(event);
              if (frame.kind === "add") latest.current.add(frame.event);
              else if (frame.kind === "done") {
                finish(ref);
                latest.current.onDone();
              } else if (frame.kind === "failed") {
                finish(ref);
                setFailure(extendFailedText(frame.code));
              }
            });
          }
          source.onerror = () => {
            if (source.readyState === CLOSED) {
              finish(ref);
              setFailure(extendFailedText("generation_failed"));
            }
          };
        });
    },
    [topicId, finish],
  );

  return { extending, failure, start };
}
