// Runs the ELK layout in a Web Worker and returns node positions. The main thread never lays
// anything out: without Worker support there are no positions and the canvas stays empty.
import { useEffect, useMemo, useRef, useState } from "react";

import {
  type LayoutClient,
  type LayoutInput,
  type LayoutWorker,
  type Positions,
  createLayoutClient,
} from "@/lib/map/layout";
import { type MapState, drawableEdges, rootRef } from "@/lib/map/reducer";

/** Wait this long for more nodes before laying out again, so a burst costs one layout. */
export const LAYOUT_DEBOUNCE_MS = 90;

const EMPTY: Positions = new Map();

function browserWorker(): LayoutWorker | null {
  if (typeof Worker === "undefined") return null;
  return new Worker(new URL("./layout.worker.ts", import.meta.url), {
    type: "module",
  }) as unknown as LayoutWorker;
}

export function layoutInput(state: MapState): LayoutInput {
  return {
    rootRef: rootRef(state),
    refs: state.nodes.map((node) => node.ref),
    edges: drawableEdges(state).map((edge) => [edge.src, edge.dst] as const),
  };
}

export function useLayout(
  state: MapState,
  createWorker: () => LayoutWorker | null = browserWorker,
): Positions {
  const clientRef = useRef<LayoutClient | null>(null);
  const [positions, setPositions] = useState<Positions>(EMPTY);

  const input = useMemo(() => layoutInput(state), [state]);
  const signature = `${input.rootRef}|${input.refs.length}|${input.edges.length}`;
  const empty = input.refs.length === 0;

  useEffect(
    () => () => {
      clientRef.current?.dispose();
      clientRef.current = null;
    },
    [],
  );

  useEffect(() => {
    if (empty) return;
    let live = true;
    const timer = setTimeout(() => {
      if (clientRef.current === null) {
        const worker = createWorker();
        if (worker === null) return;
        clientRef.current = createLayoutClient(worker);
      }
      void clientRef.current.layout(input).then((result) => {
        if (live && result !== null) setPositions(result);
      });
    }, LAYOUT_DEBOUNCE_MS);
    return () => {
      live = false;
      clearTimeout(timer);
    };
    // `signature` stands for the input: a layout is needed only when nodes or edges change.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [empty, signature]);

  return empty ? EMPTY : positions;
}
