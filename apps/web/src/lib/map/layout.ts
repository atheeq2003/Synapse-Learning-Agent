// Layout: ELK runs in a Web Worker so the page never freezes while a map grows. This file holds
// the pure graph builder (shared with the worker) and the client that talks to the worker.
import type { ElkNode } from "elkjs/lib/elk-api";

export const CONCEPT_SIZE = { width: 208, height: 52 } as const;
export const ROOT_SIZE = { width: 188, height: 60 } as const;
// DESIGN.md: node-gap-rank 96px between ranks, node-gap-sibling 32px between siblings.
export const RANK_GAP = 96;
export const SIBLING_GAP = 32;

export type LayoutInput = {
  rootRef: string | null;
  refs: readonly string[];
  /** `[prerequisite, dependent]` pairs. */
  edges: readonly (readonly [string, string])[];
};

export type Positions = ReadonlyMap<string, { x: number; y: number }>;

/** The ELK graph: layered, left to right, so prerequisites flow into the root on the right. */
export function buildElkGraph(input: LayoutInput): ElkNode {
  const known = new Set(input.refs);
  return {
    id: "map",
    layoutOptions: {
      "elk.algorithm": "layered",
      "elk.direction": "RIGHT",
      "elk.layered.spacing.nodeNodeBetweenLayers": String(RANK_GAP),
      "elk.spacing.nodeNode": String(SIBLING_GAP),
      "elk.layered.nodePlacement.strategy": "NETWORK_SIMPLEX",
      "elk.edgeRouting": "POLYLINE",
    },
    children: input.refs.map((ref) => ({
      id: ref,
      ...(ref === input.rootRef ? ROOT_SIZE : CONCEPT_SIZE),
    })),
    edges: input.edges
      .filter(([src, dst]) => known.has(src) && known.has(dst))
      .map(([src, dst]) => ({ id: `${src}>${dst}`, sources: [src], targets: [dst] })),
  };
}

export function positionsOf(graph: ElkNode): Positions {
  const out = new Map<string, { x: number; y: number }>();
  for (const child of graph.children ?? []) out.set(child.id, { x: child.x ?? 0, y: child.y ?? 0 });
  return out;
}

export type WorkerRequest = { id: number; input: LayoutInput };
export type WorkerResponse =
  | { id: number; positions: [string, { x: number; y: number }][] }
  | { id: number; error: true };

/** The part of `Worker` the client uses. */
export type LayoutWorker = {
  postMessage(message: WorkerRequest): void;
  terminate(): void;
  onmessage: ((event: MessageEvent<WorkerResponse>) => void) | null;
  onerror: ((event: Event) => void) | null;
};

export type LayoutClient = {
  /** Lay out `input`. A newer call makes an older one that is still running resolve to null. */
  layout(input: LayoutInput): Promise<Positions | null>;
  dispose(): void;
};

export function createLayoutClient(worker: LayoutWorker): LayoutClient {
  let counter = 0;
  const waiting = new Map<number, (positions: Positions | null) => void>();
  const settle = (id: number, positions: Positions | null) => {
    waiting.get(id)?.(positions);
    waiting.delete(id);
  };
  worker.onmessage = ({ data }) => {
    // Answers to superseded requests are dropped: only the latest request counts.
    if (data.id !== counter) return settle(data.id, null);
    settle(data.id, "error" in data ? null : new Map(data.positions));
  };
  worker.onerror = () => {
    for (const id of [...waiting.keys()]) settle(id, null);
  };
  return {
    layout(input) {
      const id = ++counter;
      for (const older of [...waiting.keys()]) if (older < id) settle(older, null);
      return new Promise((resolve) => {
        waiting.set(id, resolve);
        worker.postMessage({ id, input });
      });
    },
    dispose() {
      for (const id of [...waiting.keys()]) settle(id, null);
      worker.terminate();
    },
  };
}
