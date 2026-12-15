// Reads `GET /v1/agent/runs/{id}/stream` into a run view. The browser's EventSource reconnects on its
// own and resends `Last-Event-ID`; the source is injected so a test can stand in for it.
import { useCallback, useEffect, useReducer, useState } from "react";

import { api } from "@/lib/api";
import { API_BASE_URL } from "@/lib/config";
import { CLOSED, type SourceFactory, browserSource } from "@/lib/map/source";
import {
  type RunEvent,
  type RunView,
  initialView,
  lostView,
  parseRunEvent,
  reduceRun,
} from "@/lib/agents/run";

export const RUN_EVENT_TYPES = [
  "agent.route",
  "agent.step",
  "agent.tool",
  "agent.partial",
  "agent.result",
  "agent.stopped",
] as const;

export function runStreamUrl(runId: string, baseUrl: string = API_BASE_URL): string {
  return `${baseUrl.replace(/\/$/, "")}/v1/agent/runs/${encodeURIComponent(runId)}/stream`;
}

type Action = { kind: "event"; event: RunEvent } | { kind: "lost" };

function reducer(view: RunView, action: Action): RunView {
  return action.kind === "lost" ? lostView(view) : reduceRun(view, action.event);
}

export type AgentRun = {
  view: RunView;
  /** Ask the run to stop at its next step. The stream then reports the stop. */
  cancel: () => Promise<void>;
};

export function useAgentRun(runId: string, createSource: SourceFactory = browserSource): AgentRun {
  const [view, dispatch] = useReducer(reducer, runId, initialView);
  const [cancelling, setCancelling] = useState(false);

  useEffect(() => {
    const source = createSource(runStreamUrl(runId));
    let finished = false;
    const finish = () => {
      finished = true;
      source.close();
    };
    source.onerror = () => {
      if (finished) return;
      // The server refused the stream (not yours, not found, not signed in): nothing to resume.
      if (source.readyState === CLOSED) {
        dispatch({ kind: "lost" });
        finish();
      }
    };
    for (const type of RUN_EVENT_TYPES) {
      source.addEventListener(type, (message) => {
        const event = parseRunEvent(message.data);
        if (event === null) return;
        dispatch({ kind: "event", event });
        if (event.type === "agent.stopped") finish();
      });
    }
    return () => {
      finished = true;
      source.close();
    };
  }, [runId, createSource]);

  const cancel = useCallback(async () => {
    if (cancelling) return;
    setCancelling(true);
    await api().cancelAgentRun(runId);
    setCancelling(false);
  }, [cancelling, runId]);

  return { view, cancel };
}
