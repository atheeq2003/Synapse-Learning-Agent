import { act, renderHook } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import type { StreamSource } from "@/lib/map/stream";
import { useMoreDepth } from "@/lib/map/use-more-depth";

const startDepth = vi.fn();
vi.mock("@/lib/api", async (original) => ({
  ...(await original<typeof import("@/lib/api")>()),
  api: () => ({ startDepth }),
}));

class FakeSource implements StreamSource {
  readyState = 1;
  closed = false;
  onopen: ((event: Event) => void) | null = null;
  onerror: ((event: Event) => void) | null = null;
  private listeners = new Map<string, (event: MessageEvent<string>) => void>();
  constructor(readonly url: string) {}
  addEventListener(type: string, listener: (event: MessageEvent<string>) => void) {
    this.listeners.set(type, listener);
  }
  close() {
    this.closed = true;
  }
  send(type: string, body: object) {
    this.listeners.get(type)?.(new MessageEvent(type, { data: JSON.stringify({ v: 1, type, ...body }) }));
  }
}

const node = { ref: "deep", name: "Deep", description: "", depth: 3 };

describe("useMoreDepth", () => {
  it("shows a ring while the children stream, adds them, then ends the map", async () => {
    startDepth.mockResolvedValueOnce({ ok: true, data: { extension_id: "e-1", status: "running" } });
    const sources: FakeSource[] = [];
    const first = (): FakeSource => {
      const source = sources[0];
      if (!source) throw new Error("no stream was opened");
      return source;
    };
    const add = vi.fn();
    const onDone = vi.fn();
    const { result } = renderHook(() =>
      useMoreDepth("t-1", add, onDone, (url) => {
        const source = new FakeSource(url);
        sources.push(source);
        return source;
      }),
    );

    await act(async () => result.current.start("limits", "c-1"));
    expect(startDepth).toHaveBeenCalledWith("t-1", "c-1", 2);
    expect(first().url).toMatch(/\/v1\/topics\/t-1\/extensions\/e-1\/stream$/);
    expect(result.current.extending.has("limits")).toBe(true);

    act(() => first().send("map.node", node));
    expect(add).toHaveBeenCalledWith(expect.objectContaining({ type: "map.node", ref: "deep" }));

    act(() => first().send("map.done", { base_map_id: "m", nodes: 1, edges: 0, dropped_edges: [] }));
    expect(onDone).toHaveBeenCalledTimes(1);
    expect(first().closed).toBe(true);
    expect(result.current.extending.has("limits")).toBe(false);
  });

  it("uses an extension that is already done without opening a stream", async () => {
    startDepth.mockResolvedValueOnce({ ok: true, data: { extension_id: "e-2", status: "done" } });
    const create = vi.fn();
    const onDone = vi.fn();
    const { result } = renderHook(() => useMoreDepth("t-1", vi.fn(), onDone, create));
    await act(async () => result.current.start("limits", "c-1"));
    expect(create).not.toHaveBeenCalled();
    expect(onDone).toHaveBeenCalledTimes(1);
  });

  it("says why when the request is refused, and keeps the map as it was", async () => {
    startDepth.mockResolvedValueOnce({ ok: false, code: "map_not_ready", status: 409, retryAfter: null });
    const { result } = renderHook(() => useMoreDepth("t-1", vi.fn(), vi.fn(), vi.fn()));
    await act(async () => result.current.start("limits", "c-1"));
    expect(result.current.failure).toBe("The map is still being built. Try again when it is ready.");
    expect(result.current.extending.size).toBe(0);
  });
});
