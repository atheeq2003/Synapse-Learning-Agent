"use client";

import { useCallback, useEffect, useReducer, useRef } from "react";

import { api } from "@/lib/api";
import { failureText } from "@/lib/messages";
import { readTutorStream } from "@/lib/tutor/stream";
import { INITIAL_THREAD, type ThreadState, reduceThread } from "@/lib/tutor/thread";

/** The learner's first message in a new thread: the API needs one, and it asks for the explanation. */
export function openingRequest(name: string): string {
  return `Explain ${name}: what it is, why it matters, and one small example.`;
}

export type Thread = ThreadState & {
  send: (content: string) => Promise<void>;
  retry: (messageId: string) => Promise<void>;
};

/** Opens the concept's thread, streams the first explanation of a new one, and sends and retries. */
export function useThread(conceptId: string, conceptName: string): Thread {
  const [state, dispatch] = useReducer(reduceThread, INITIAL_THREAD);
  const threadId = useRef<string | null>(null);
  const busy = useRef(false);
  const abort = useRef<AbortController | null>(null);
  const counter = useRef(0);

  const run = useCallback(async (body: { content?: string; retryMessageId?: string }) => {
    const id = threadId.current;
    if (id === null || busy.current) return;
    busy.current = true;
    const tempId = `pending-${(counter.current += 1)}`;
    dispatch({ type: "sending", tempId, content: body.content ?? null, retryId: body.retryMessageId ?? null });
    const controller = new AbortController();
    abort.current = controller;
    try {
      const result = await api().sendMessage(id, body, controller.signal);
      if (!result.ok) {
        const reloaded = await api().getThread(id);
        dispatch({
          type: "refused",
          notice:
            result.code === "stream_in_progress"
              ? "The tutor is still replying. Wait a moment."
              : failureText(result),
          messages: reloaded.ok ? reloaded.data.messages : undefined,
        });
        return;
      }
      let ended = false;
      await readTutorStream(result.data, (event) => {
        if (event.type === "msg.done" || event.type === "msg.error") ended = true;
        dispatch({ type: "event", event, tempId });
      });
      if (!ended) dispatch({ type: "broken" });
    } catch {
      if (!controller.signal.aborted) dispatch({ type: "broken" });
    } finally {
      busy.current = false;
    }
  }, []);

  useEffect(() => {
    let cancelled = false;
    void api()
      .openThread(conceptId)
      .then((result) => {
        if (cancelled) return;
        if (!result.ok) {
          dispatch({ type: "unavailable" });
          return;
        }
        threadId.current = result.data.id;
        dispatch({ type: "loaded", threadId: result.data.id, messages: result.data.messages });
        // A new thread explains the concept without being asked.
        if (result.data.messages.length === 0) void run({ content: openingRequest(conceptName) });
      });
    return () => {
      cancelled = true;
      abort.current?.abort();
    };
  }, [conceptId, conceptName, run]);

  const send = useCallback((content: string) => run({ content }), [run]);
  const retry = useCallback((messageId: string) => run({ retryMessageId: messageId }), [run]);
  return { ...state, send, retry };
}
