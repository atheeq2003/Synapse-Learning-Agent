// The ELK layout worker. Loaded with `new Worker(new URL("./layout.worker.ts", import.meta.url))`.
import ELK from "elkjs/lib/elk.bundled.js";

import { buildElkGraph, positionsOf, type WorkerRequest, type WorkerResponse } from "./layout";

const elk = new ELK();
const scope = self as unknown as {
  onmessage: ((event: MessageEvent<WorkerRequest>) => void) | null;
  postMessage(message: WorkerResponse): void;
};

scope.onmessage = ({ data }) => {
  elk
    .layout(buildElkGraph(data.input))
    .then((graph) => scope.postMessage({ id: data.id, positions: [...positionsOf(graph)] }))
    .catch(() => scope.postMessage({ id: data.id, error: true }));
};
