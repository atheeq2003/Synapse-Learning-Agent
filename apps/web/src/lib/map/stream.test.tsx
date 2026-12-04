import { act, renderHook } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { MAX_FAILED_ATTEMPTS, type StreamSource, streamUrl, useMapStream } from "@/lib/map/stream";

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
  send(body: object, id = "1-0") {
    const event = body as { type: string };
    this.listeners.get(event.type)?.(
      new MessageEvent(event.type, { data: JSON.stringify({ v: 1, ...body }), lastEventId: id }),
    );
  }
  raw(type: string, data: string) {
    this.listeners.get(type)?.(new MessageEvent(type, { data, lastEventId: "1-0" }));
  }
  fail() {
    this.onerror?.(new Event("error"));
  }
}

function setup() {
  const sources: FakeSource[] = [];
  const hook = renderHook(() =>
    useMapStream("topic-1", (url) => {
      const source = new FakeSource(url);
      sources.push(source);
      return source;
    }),
  );
  return { sources, hook };
}

const node = (ref: string, depth = 1) => ({
  type: "map.node",
  ref,
  name: ref,
  description: "",
  depth,
});

describe("useMapStream", () => {
  it("opens the topic's stream with the API address", () => {
    const { sources } = setup();
    expect(sources[0]?.url).toBe(streamUrl("topic-1"));
    expect(streamUrl("a b", "http://api.test/")).toBe("http://api.test/v1/topics/a%20b/map/stream");
  });

  it("builds the map from the frames and closes after map.done", () => {
    const { sources, hook } = setup();
    const source = sources[0] as FakeSource;
    act(() => {
      source.onopen?.(new Event("open"));
      source.send(node("root", 0));
      source.send(node("a"));
      source.send({ type: "map.edge", src: "a", dst: "root", edge_type: "prerequisite_of" });
    });
    expect(hook.result.current.state.nodes).toHaveLength(2);
    expect(hook.result.current.connection).toBe("open");
    act(() =>
      source.send({
        type: "map.done",
        base_map_id: "x",
        nodes: 2,
        edges: 1,
        dropped_edges: [],
      }),
    );
    expect(hook.result.current.state.status).toBe("done");
    expect(source.closed).toBe(true);
  });

  it("treats frames without an id as the stored map", () => {
    const { sources, hook } = setup();
    act(() => (sources[0] as FakeSource).send(node("root", 0), ""));
    expect(hook.result.current.state.source).toBe("snapshot");
  });

  it("says Reconnecting, keeps its nodes and does not duplicate them on resume", () => {
    const { sources, hook } = setup();
    const source = sources[0] as FakeSource;
    act(() => source.send(node("root", 0)));
    act(() => source.fail());
    expect(hook.result.current.connection).toBe("reconnecting");
    expect(hook.result.current.state.nodes).toHaveLength(1);
    act(() => {
      source.onopen?.(new Event("open"));
      source.send(node("root", 0), "2-0");
      source.send(node("a"), "3-0");
    });
    expect(hook.result.current.connection).toBe("open");
    expect(hook.result.current.state.nodes.map((n) => n.ref)).toEqual(["root", "a"]);
  });

  it("gives up after repeated failures", () => {
    const { sources, hook } = setup();
    const source = sources[0] as FakeSource;
    act(() => {
      for (let i = 0; i < MAX_FAILED_ATTEMPTS; i++) source.fail();
    });
    expect(hook.result.current.state.failure).toBe("connection_lost");
    expect(source.closed).toBe(true);
  });

  it("reports an unavailable map when the server closes the stream", () => {
    const { sources, hook } = setup();
    const source = sources[0] as FakeSource;
    source.readyState = 2;
    act(() => source.fail());
    expect(hook.result.current.connection).toBe("unavailable");
  });

  it("ignores frames it cannot read", () => {
    const { sources, hook } = setup();
    act(() => (sources[0] as FakeSource).raw("map.node", "{"));
    expect(hook.result.current.state.nodes).toHaveLength(0);
  });

  it("restart opens a fresh stream with empty state", () => {
    const { sources, hook } = setup();
    act(() => (sources[0] as FakeSource).send({ type: "map.failed", code: "lease_lost" }));
    expect(hook.result.current.state.status).toBe("failed");
    act(() => hook.result.current.restart());
    expect(sources).toHaveLength(2);
    expect(hook.result.current.state.status).toBe("building");
    expect(hook.result.current.state.nodes).toHaveLength(0);
  });
});
