"use client";

import {
  Background,
  type EdgeTypes,
  MiniMap,
  type NodeTypes,
  ReactFlow,
  ReactFlowProvider,
  useReactFlow,
  useViewport,
} from "@xyflow/react";
import { Crosshair } from "lucide-react";
import { useCallback, useEffect, useMemo, useState } from "react";
import "@xyflow/react/dist/style.css";

import { ConceptNode, type ConceptFlowNode } from "@/components/map/concept-node";
import { EdgeMarkers, PrerequisiteEdge, type PrerequisiteEdgeType } from "@/components/map/prerequisite-edge";
import { RootNode, type RootFlowNode } from "@/components/map/root-node";
import { Button } from "@/components/ui/button";
import { LARGE_MAP, enterDelay } from "@/lib/map/announce";
import { type LayoutWorker } from "@/lib/map/layout";
import { type MapState, drawableEdges, rootRef } from "@/lib/map/reducer";
import { useLayout } from "@/lib/map/use-layout";

const NODE_TYPES: NodeTypes = { concept: ConceptNode, root: RootNode };
const EDGE_TYPES: EdgeTypes = { prerequisite: PrerequisiteEdge };

/** Zoom below which labels hide on a large map (14px labels stay at least 11px when shown). */
const LABEL_ZOOM = 0.75;

type FlowNode = ConceptFlowNode | RootFlowNode;

export function MapCanvas(props: { state: MapState; reducedMotion: boolean; createWorker?: () => LayoutWorker | null }) {
  return (
    <ReactFlowProvider>
      <Canvas {...props} />
    </ReactFlowProvider>
  );
}

function Canvas({
  state,
  reducedMotion,
  createWorker,
}: {
  state: MapState;
  reducedMotion: boolean;
  createWorker?: () => LayoutWorker | null;
}) {
  const positions = useLayout(state, createWorker);
  const { fitView } = useReactFlow();
  const [moved, setMoved] = useState(false);
  const large = state.nodes.length > LARGE_MAP;
  const { zoom } = useViewport();
  const root = rootRef(state);
  const incomplete = state.status === "failed";
  const snapshot = state.source === "snapshot";

  const nodes = useMemo<FlowNode[]>(() => {
    const out: FlowNode[] = [];
    state.nodes.forEach((node, index) => {
      const position = positions.get(node.ref);
      if (position === undefined) return;
      const delay = enterDelay(index, snapshot);
      if (node.ref === root) {
        out.push({ id: node.ref, type: "root", position, draggable: false, data: { name: node.name, incomplete, delay } });
        return;
      }
      out.push({
        id: node.ref,
        type: "concept",
        position,
        draggable: false,
        data: {
          name: node.name,
          description: node.description,
          knowledge: "unknown",
          incomplete,
          onPath: false,
          next: false,
          delay,
        },
      });
    });
    return out;
  }, [state.nodes, positions, root, incomplete, snapshot]);

  const edges = useMemo<PrerequisiteEdgeType[]>(
    () =>
      drawableEdges(state)
        .filter((edge) => positions.has(edge.src) && positions.has(edge.dst))
        .map((edge) => ({ id: edge.id, source: edge.src, target: edge.dst, type: "prerequisite" as const })),
    [state, positions],
  );

  const recenter = useCallback(() => {
    // A big map starts on the root and its first ring, where the learner begins.
    const near = large ? state.nodes.filter((node) => node.depth <= 1).map((node) => ({ id: node.ref })) : undefined;
    void fitView({ padding: 0.2, maxZoom: 1.25, duration: reducedMotion ? 0 : 300, nodes: near });
  }, [fitView, large, state.nodes, reducedMotion]);

  // Keep the map in view while it grows, until the learner pans or zooms.
  useEffect(() => {
    if (!moved && nodes.length > 0) recenter();
    // Fit on layout changes, not on every render.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [positions, moved]);

  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      const target = event.target as HTMLElement | null;
      if (event.key.toLowerCase() !== "f" || event.ctrlKey || event.metaKey || event.altKey) return;
      if (target && /^(input|textarea|select)$/i.test(target.tagName)) return;
      setMoved(false);
      recenter();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [recenter]);

  return (
    <div
      className="map-canvas relative h-full min-h-[360px] overflow-hidden rounded-lg border border-border bg-canvas"
      data-reduced-motion={reducedMotion || undefined}
      data-low-zoom={large && zoom < LABEL_ZOOM ? "true" : undefined}
      data-testid="map-canvas"
    >
      <EdgeMarkers />
      <ReactFlow
        nodes={nodes}
        edges={edges}
        nodeTypes={NODE_TYPES}
        edgeTypes={EDGE_TYPES}
        nodesDraggable={false}
        nodesConnectable={false}
        elementsSelectable
        minZoom={0.1}
        maxZoom={2}
        onlyRenderVisibleElements={large}
        onMoveStart={(event) => {
          // A move with no event is our own fit; only the learner's pan or zoom stops auto-fit.
          if (event) setMoved(true);
        }}
        aria-label="Prerequisite map"
      >
        <Background gap={24} />
        {large && <MiniMap pannable zoomable ariaLabel="Map overview" />}
      </ReactFlow>
      {moved && (
        <Button
          variant="outline"
          size="sm"
          className="absolute bottom-3 left-3 z-10"
          onClick={() => {
            setMoved(false);
            recenter();
          }}
        >
          <Crosshair aria-hidden />
          Re-center
        </Button>
      )}
    </div>
  );
}
