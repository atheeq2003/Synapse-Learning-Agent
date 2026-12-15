// The state of one agent run as the activity panel shows it. A reducer over the run's events: the
// route, the plain step lines, the answer (final, or partial when the run ended early) and the stop.
// The web only folds what the API sent; it decides no route, no stop and no state.
import { specialistStep, stopText, toolStep } from "@/lib/agents/copy";

export type RunEvent =
  | { type: "agent.route"; route: string[] }
  | { type: "agent.step"; specialist: string; step: number }
  | { type: "agent.tool"; specialist: string; step: number; tool: string }
  | { type: "agent.partial"; specialist: string; text: string }
  | { type: "agent.result"; specialist: string; text: string }
  | { type: "agent.stopped"; stop_reason: string; cancelled: boolean; steps: number; message: string | null };

export type RunAnswer = { text: string; partial: boolean };

export type RunStop = {
  reason: string;
  cancelled: boolean;
  /** The sentence in plain words, ready to show. */
  text: string;
};

export type RunView = {
  runId: string;
  route: readonly string[];
  /** One plain line per model turn and per tool, oldest first. */
  steps: readonly string[];
  answer: RunAnswer | null;
  /** Set when the run has ended. */
  stop: RunStop | null;
  /** True when the run's stream could not be read any more (the connection gave up). */
  lost: boolean;
};

export function initialView(runId: string): RunView {
  return { runId, route: [], steps: [], answer: null, stop: null, lost: false };
}

export function reduceRun(view: RunView, event: RunEvent): RunView {
  if (view.stop !== null) return view; // nothing comes after the stop
  switch (event.type) {
    case "agent.route":
      return { ...view, route: event.route };
    case "agent.step":
      return { ...view, steps: [...view.steps, specialistStep(event.specialist)] };
    case "agent.tool":
      return { ...view, steps: [...view.steps, toolStep(event.tool)] };
    case "agent.partial":
      return { ...view, answer: { text: event.text, partial: true } };
    case "agent.result":
      return { ...view, answer: { text: event.text, partial: false } };
    case "agent.stopped":
      return {
        ...view,
        stop: {
          reason: event.stop_reason,
          cancelled: event.cancelled,
          text: stopText(event.stop_reason, event.cancelled),
        },
      };
  }
}

export function lostView(view: RunView): RunView {
  return { ...view, lost: true };
}

/** The answer from the stream, validated: an event with an unknown shape is dropped (null). */
export function parseRunEvent(data: string): RunEvent | null {
  let raw: unknown;
  try {
    raw = JSON.parse(data);
  } catch {
    return null;
  }
  if (typeof raw !== "object" || raw === null) return null;
  const event = raw as Record<string, unknown>;
  if (event.v !== 1 || typeof event.type !== "string") return null;
  const str = (key: string) => (typeof event[key] === "string" ? (event[key] as string) : null);
  const num = (key: string) => (typeof event[key] === "number" ? (event[key] as number) : null);
  switch (event.type) {
    case "agent.route": {
      const route = Array.isArray(event.route) ? event.route : null;
      if (route === null || !route.every((name) => typeof name === "string")) return null;
      return { type: "agent.route", route: route as string[] };
    }
    case "agent.step": {
      const specialist = str("specialist");
      const step = num("step");
      if (specialist === null || step === null) return null;
      return { type: "agent.step", specialist, step };
    }
    case "agent.tool": {
      const specialist = str("specialist");
      const step = num("step");
      const tool = str("tool");
      if (specialist === null || step === null || tool === null) return null;
      return { type: "agent.tool", specialist, step, tool };
    }
    case "agent.partial":
    case "agent.result": {
      const specialist = str("specialist");
      const text = str("text");
      if (specialist === null || text === null) return null;
      return { type: event.type, specialist, text };
    }
    case "agent.stopped": {
      const reason = str("stop_reason");
      const cancelled = event.cancelled;
      const steps = num("steps");
      if (reason === null || typeof cancelled !== "boolean" || steps === null) return null;
      const message = event.message === null || event.message === undefined ? null : str("message");
      return { type: "agent.stopped", stop_reason: reason, cancelled, steps, message };
    }
    default:
      return null;
  }
}
