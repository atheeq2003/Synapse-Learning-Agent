import { describe, expect, it } from "vitest";

import {
  type LayoutWorker,
  type WorkerRequest,
  type WorkerResponse,
  buildElkGraph,
  createLayoutClient,
  positionsOf,
} from "@/lib/map/layout";

describe("buildElkGraph", () => {
  const graph = buildElkGraph({
    rootRef: "root",
    refs: ["root", "a", "b"],
    edges: [
      ["a", "root"],
      ["b", "root"],
      ["ghost", "root"],
    ],
  });

  it("lays out layered, left to right, with the design gaps", () => {
    expect(graph.layoutOptions).toMatchObject({
      "elk.algorithm": "layered",
      "elk.direction": "RIGHT",
      "elk.layered.spacing.nodeNodeBetweenLayers": "96",
      "elk.spacing.nodeNode": "32",
    });
  });

  it("makes the root larger and drops edges to nodes that have not arrived", () => {
    const sizes = Object.fromEntries((graph.children ?? []).map((c) => [c.id, c.width]));
    expect(sizes.root).toBeGreaterThan(0);
    expect(sizes.root).not.toBe(sizes.a);
    expect(graph.edges?.map((e) => e.id)).toEqual(["a>root", "b>root"]);
  });

  it("reads positions back by ref", () => {
    const out = positionsOf({ id: "map", children: [{ id: "a", x: 4, y: 8 }, { id: "b" }] });
    expect(out.get("a")).toEqual({ x: 4, y: 8 });
    expect(out.get("b")).toEqual({ x: 0, y: 0 });
  });
});

function fakeWorker() {
  const sent: WorkerRequest[] = [];
  const worker: LayoutWorker = {
    onmessage: null,
    onerror: null,
    postMessage: (message) => sent.push(message),
    terminate: () => undefined,
  };
  const reply = (body: WorkerResponse) => worker.onmessage?.({ data: body } as MessageEvent<WorkerResponse>);
  return { worker, sent, reply };
}
const input = { rootRef: "r", refs: ["r"], edges: [] };

describe("createLayoutClient", () => {
  it("resolves with the positions the worker sends", async () => {
    const { worker, sent, reply } = fakeWorker();
    const pending = createLayoutClient(worker).layout(input);
    reply({ id: sent[0]?.id ?? 0, positions: [["r", { x: 1, y: 2 }]] });
    expect((await pending)?.get("r")).toEqual({ x: 1, y: 2 });
  });

  it("only the latest request counts", async () => {
    const { worker, sent, reply } = fakeWorker();
    const client = createLayoutClient(worker);
    const first = client.layout(input);
    const second = client.layout(input);
    expect(await first).toBeNull();
    reply({ id: sent[0]?.id ?? 0, positions: [] });
    reply({ id: sent[1]?.id ?? 0, positions: [["r", { x: 0, y: 0 }]] });
    expect((await second)?.size).toBe(1);
  });

  it("gives null for a worker error or failure and when disposed", async () => {
    const a = fakeWorker();
    const pending = createLayoutClient(a.worker).layout(input);
    a.reply({ id: a.sent[0]?.id ?? 0, error: true });
    expect(await pending).toBeNull();

    const b = fakeWorker();
    const crashed = createLayoutClient(b.worker).layout(input);
    b.worker.onerror?.(new Event("error"));
    expect(await crashed).toBeNull();

    const c = fakeWorker();
    const client = createLayoutClient(c.worker);
    const open = client.layout(input);
    client.dispose();
    expect(await open).toBeNull();
  });
});
