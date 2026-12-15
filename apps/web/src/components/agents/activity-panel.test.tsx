import { act, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, test, vi } from "vitest";

import type { Result } from "@/lib/api";

const fake = vi.hoisted(() => ({ agentRun: vi.fn(), cancelAgentRun: vi.fn() }));
vi.mock("@/lib/api", async (original) => ({
  ...(await original<typeof import("@/lib/api")>()),
  api: () => fake,
}));

import { ActivityPanel } from "./activity-panel";

const RUN = "99999999-9999-4999-8999-999999999999";
const PLAN = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa";

/** A stand-in for the browser's event source: the test emits events as the stream would. */
function fakeSource() {
  const listeners = new Map<string, (message: MessageEvent<string>) => void>();
  const source = {
    readyState: 1,
    onopen: null,
    onerror: null as ((event: Event) => void) | null,
    addEventListener(type: string, listener: (message: MessageEvent<string>) => void) {
      listeners.set(type, listener);
    },
    close: vi.fn(),
  };
  const emit = (type: string, event: Record<string, unknown>) => {
    const message = { data: JSON.stringify({ v: 1, ...event }) } as MessageEvent<string>;
    act(() => listeners.get(type)?.(message));
  };
  return { source, emit };
}

function runState(stop: string, planId: string | null = null): Result<unknown> {
  return {
    ok: true,
    data: { run_id: RUN, status: "finished", route: [], stop_reason: stop, cancelled: false, plan_id: planId },
  };
}

beforeEach(() => {
  fake.agentRun.mockReset().mockResolvedValue(runState("done"));
  fake.cancelAgentRun.mockReset().mockResolvedValue({ ok: true, data: {} });
});

describe("ActivityPanel", () => {
  test("streaming: the route as chips, the steps in plain words, a Stop button and a polite live list", () => {
    const { source, emit } = fakeSource();
    render(<ActivityPanel runId={RUN} createSource={() => source} />);
    emit("agent.route", { type: "agent.route", route: ["map", "planner"] });
    emit("agent.step", { type: "agent.step", specialist: "map", step: 1, cost_musd: 0 });
    emit("agent.tool", { type: "agent.tool", specialist: "map", step: 1, tool: "read_base_map", result_chars: 10 });

    const chips = screen.getByRole("list", { name: "Route" });
    expect(chips).toHaveTextContent("Map");
    expect(chips).toHaveTextContent("Plan");
    const steps = screen.getByRole("list", { name: "Steps" });
    expect(steps).toHaveAttribute("aria-live", "polite");
    expect(steps).toHaveTextContent("Exploring the topic…");
    expect(steps).toHaveTextContent("Looking at your map…");
    expect(screen.queryByText(/read_base_map/)).toBeNull();
    expect(screen.getByRole("button", { name: "Stop" })).toBeEnabled();
  });

  test("stopped: the reason in words, and no Stop button", async () => {
    const { source, emit } = fakeSource();
    render(<ActivityPanel runId={RUN} createSource={() => source} />);
    emit("agent.stopped", { type: "agent.stopped", stop_reason: "repeat", cancelled: false, steps: 3, message: null });
    expect(screen.getByRole("status")).toHaveTextContent("Stopped: it was repeating itself.");
    expect(screen.queryByRole("button", { name: "Stop" })).toBeNull();
    expect(source.close).toHaveBeenCalled();
    await waitFor(() => expect(fake.agentRun).toHaveBeenCalledWith(RUN));
  });

  test("partial: the answer that came before an early stop is labelled as partial", () => {
    const { source, emit } = fakeSource();
    render(<ActivityPanel runId={RUN} createSource={() => source} />);
    emit("agent.partial", { type: "agent.partial", specialist: "map", text: "Derivatives need limits." });
    emit("agent.stopped", { type: "agent.stopped", stop_reason: "max_steps", cancelled: false, steps: 8, message: null });
    expect(screen.getByRole("heading", { name: "Partial result" })).toBeVisible();
    expect(screen.getByTestId("activity-answer")).toHaveTextContent("Derivatives need limits.");
    expect(screen.getByRole("status")).toHaveTextContent("Stopped at the step limit.");
  });

  test("a finished answer is a result and links to the plan the run stored", async () => {
    fake.agentRun.mockResolvedValue(runState("done", PLAN));
    const { source, emit } = fakeSource();
    render(<ActivityPanel runId={RUN} createSource={() => source} />);
    emit("agent.result", { type: "agent.result", specialist: "planner", text: "Day 1 is limits." });
    emit("agent.stopped", { type: "agent.stopped", stop_reason: "done", cancelled: false, steps: 1, message: null });
    expect(screen.getByRole("heading", { name: "Result" })).toBeVisible();
    expect(await screen.findByRole("link", { name: "Open plan" })).toHaveAttribute("href", `/plans/${PLAN}`);
  });

  test("unroutable: the plain sentence and what to try next", () => {
    const { source, emit } = fakeSource();
    render(<ActivityPanel runId={RUN} createSource={() => source} />);
    emit("agent.stopped", { type: "agent.stopped", stop_reason: "unroutable", cancelled: false, steps: 0, message: "x" });
    expect(screen.getByRole("status")).toHaveTextContent("Synapse can't help with that here.");
    expect(screen.getByRole("status")).toHaveTextContent("Try a topic to learn");
  });

  test("budget and breaker stops each say what to do next", () => {
    const { source, emit } = fakeSource();
    const { unmount } = render(<ActivityPanel runId={RUN} createSource={() => source} />);
    emit("agent.stopped", { type: "agent.stopped", stop_reason: "budget", cancelled: false, steps: 1, message: null });
    expect(screen.getByRole("status")).toHaveTextContent("Add your own key, or self-host");
    unmount();

    const other = fakeSource();
    render(<ActivityPanel runId={RUN} createSource={() => other.source} />);
    other.emit("agent.stopped", { type: "agent.stopped", stop_reason: "breaker_open", cancelled: false, steps: 0, message: null });
    expect(screen.getByRole("status")).toHaveTextContent("Cached maps, threads and reviews still work.");
  });

  test("a lost connection says so and offers no Stop", () => {
    const { source } = fakeSource();
    source.readyState = 2;
    render(<ActivityPanel runId={RUN} createSource={() => source} />);
    act(() => source.onerror?.(new Event("error")));
    expect(screen.getByRole("alert")).toHaveTextContent("The connection to this run was lost.");
    expect(screen.queryByRole("button", { name: "Stop" })).toBeNull();
  });

  test("Stop asks the API to cancel the run", async () => {
    const { source } = fakeSource();
    render(<ActivityPanel runId={RUN} createSource={() => source} />);
    screen.getByRole("button", { name: "Stop" }).click();
    await waitFor(() => expect(fake.cancelAgentRun).toHaveBeenCalledWith(RUN));
  });
});
