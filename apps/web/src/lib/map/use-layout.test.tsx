import { act, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { LayoutWorker, WorkerRequest, WorkerResponse } from "@/lib/map/layout";
import { INITIAL_STATE, type MapState } from "@/lib/map/reducer";
import { LAYOUT_DEBOUNCE_MS, layoutInput, useLayout } from "@/lib/map/use-layout";

const withNodes = (refs: string[]): MapState => ({
  ...INITIAL_STATE,
  nodes: refs.map((ref, i) => ({ ref, name: ref, description: "", depth: i === 0 ? 0 : 1 })),
  edges: refs.slice(1).map((ref) => ({ id: `${ref}>${refs[0]}`, src: ref, dst: refs[0] as string })),
});

describe("layoutInput", () => {
  it("names the root and keeps only edges between shown nodes", () => {
    const state = { ...withNodes(["r", "a"]), edges: [{ id: "x", src: "ghost", dst: "r" }, { id: "y", src: "a", dst: "r" }] };
    expect(layoutInput(state)).toEqual({ rootRef: "r", refs: ["r", "a"], edges: [["a", "r"]] });
  });
});

describe("useLayout", () => {
  beforeEach(() => vi.useFakeTimers());
  afterEach(() => vi.useRealTimers());

  function worker() {
    const sent: WorkerRequest[] = [];
    const w: LayoutWorker = {
      onmessage: null,
      onerror: null,
      postMessage: (m) => {
        sent.push(m);
        queueMicrotask(() =>
          w.onmessage?.({
            data: { id: m.id, positions: m.input.refs.map((r, i) => [r, { x: i * 10, y: 0 }]) },
          } as MessageEvent<WorkerResponse>),
        );
      },
      terminate: vi.fn(),
    };
    return { w, sent };
  }

  it("lays out after a pause and returns the positions", async () => {
    const { w, sent } = worker();
    const { result } = renderHook(() => useLayout(withNodes(["r", "a"]), () => w));
    expect(result.current.size).toBe(0);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(LAYOUT_DEBOUNCE_MS + 5);
    });
    expect(sent).toHaveLength(1);
    expect(result.current.get("a")).toEqual({ x: 10, y: 0 });
  });

  it("does nothing without Worker support and for an empty map", async () => {
    const none = renderHook(() => useLayout(withNodes(["r"]), () => null));
    await act(async () => {
      await vi.advanceTimersByTimeAsync(LAYOUT_DEBOUNCE_MS + 5);
    });
    expect(none.result.current.size).toBe(0);
    const { w, sent } = worker();
    renderHook(() => useLayout(INITIAL_STATE, () => w));
    await act(async () => {
      await vi.advanceTimersByTimeAsync(LAYOUT_DEBOUNCE_MS + 5);
    });
    expect(sent).toHaveLength(0);
  });

  it("stops the worker on unmount", async () => {
    const { w } = worker();
    const { unmount } = renderHook(() => useLayout(withNodes(["r"]), () => w));
    await act(async () => {
      await vi.advanceTimersByTimeAsync(LAYOUT_DEBOUNCE_MS + 5);
    });
    unmount();
    expect(w.terminate).toHaveBeenCalled();
  });
});
