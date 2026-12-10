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
import { PATH_STEP_MS } from "@/lib/map/personal";
import { type MapState, drawableEdges, rootRef } from "@/lib/map/reducer";
import { useLayout } from "@/lib/map/use-layout";

const NODE_TYPES: NodeTypes = { concept: ConceptNode, root: RootNode };
const EDGE_TYPES: EdgeTypes = { prerequisite: PrerequisiteEdge };

/** Zoom below which labels hide on a large map (14px labels stay at least 11px when shown). */
const LABEL_ZOOM = 0.75;

type FlowNode = ConceptFlowNode | RootFlowNode;

/** Pan to a node. A new `seq` pans again to the same node. */
export type Focus = { ref: string; seq: number };

type CanvasProps = {
  state: MapState;
  reducedMotion: boolean;
  createWorker?: () => LayoutWorker | null;
  /** Known concepts shown again by "Reveal" are drawn faded. */
  reveal?: boolean;
  focus?: Focus | null;
  onOpenRoot?: () => void;
  /** The one concept node selected (click, or Enter on a focused node), or null. */
  onSelect?: (ref: string | null) => void;
  /** A node's score was clicked. */
  onOpenScore?: (ref: string) => void;
  /** Chip words by node ref ("Preparing questions", "Verifying"). */
  chips?: Readonly<Record<string, string>>;
  /** The ref of the selected concept node, if any. */
  selected?: string | null;
  /** Nodes the probe proved, by ref, with the ref of the node each shrinks toward (250 ms). */
  leaving?: Readonly<Record<string, string>>;
  /** Nodes the probe opened, by ref, with their place in the 60 ms stagger. */
  unfold?: Readonly<Record<string, number>>;
  /** Nodes whose state a quick check moved, by ref: Learned or Fading arrives on the node. */
  arrivals?: Readonly<Record<string, "learned" | "fading">>;
};

/** How far a leaving node travels to sit on the node it shrinks toward (a straight line). */
function leavingOffset(
  ref: string,
  leaving: Readonly<Record<string, string>> | undefined,
  positions: ReadonlyMap<string, { x: number; y: number }>,
): { dx: number; dy: number } | undefined {
  if (leaving === undefined || !(ref in leaving)) return undefined;
  const from = positions.get(ref);
  const to = positions.get(leaving[ref] ?? "");
  if (from === undefined) return undefined;
  return to === undefined ? { dx: 0, dy: 0 } : { dx: to.x - from.x, dy: to.y - from.y };
}

export function MapCanvas(props: CanvasProps) {
  return (
    <ReactFlowProvider>
      <Canvas {...props} />
    </ReactFlowProvider>
  );
}

function Canvas({ state, reducedMotion, createWorker, reveal = false, focus = null, onOpenRoot, onSelect, selected = null, chips, leaving, unfold, arrivals, onOpenScore }: CanvasProps) {
  const positions = useLayout(state, createWorker);
  const { fitView } = useReactFlow();
  const [moved, setMoved] = useState(false);
  // The last path-chip pan the learner has returned from. A newer pan leaves the view "away".
  const [homeSeq, setHomeSeq] = useState(0);
  const away = moved || (focus !== null && focus.seq > homeSeq);
  const returnHome = useCallback(() => {
    setMoved(false);
    setHomeSeq(focus?.seq ?? 0);
  }, [focus]);
  const large = state.nodes.length > LARGE_MAP;
  const { zoom } = useViewport();
  const root = rootRef(state);
  const incomplete = state.status === "failed";
  const snapshot = state.source === "snapshot";

  const path = state.status === "done" ? state.path : null;

  const nodes = useMemo<FlowNode[]>(() => {
    const out: FlowNode[] = [];
    const steps = new Map((path ?? []).map((ref, index) => [ref, index]));
    state.nodes.forEach((node, index) => {
      const position = positions.get(node.ref);
      if (position === undefined) return;
      const delay = enterDelay(index, snapshot);
      if (node.ref === root) {
        out.push({ id: node.ref, type: "root", position, draggable: false, data: { name: node.name, incomplete, delay, onOpen: state.status === "done" ? onOpenRoot : undefined } });
        return;
      }
      const known = state.knowledge[node.ref];
      const step = steps.get(node.ref);
      out.push({
        id: node.ref,
        type: "concept",
        position,
        draggable: false,
        selected: node.ref === selected,
        data: {
          name: node.name,
          description: node.description,
          knowledge: known?.state ?? "unknown",
          misconception: known?.misconception ?? false,
          score: known?.score,
          onOpenScore: onOpenScore && (() => onOpenScore(node.ref)),
          incomplete,
          onPath: step !== undefined,
          next: step === 0,
          pruned: reveal && known !== undefined && known.revealable,
          pathDelay: (step ?? 0) * PATH_STEP_MS,
          delay,
          chip: chips?.[node.ref],
          leaving: leavingOffset(node.ref, leaving, positions),
          unfold: unfold?.[node.ref],
          arrival: arrivals?.[node.ref],
        },
      });
    });
    return out;
  }, [state.nodes, state.knowledge, state.status, path, positions, root, incomplete, snapshot, reveal, onOpenRoot, chips, selected, leaving, unfold, arrivals, onOpenScore]);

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
    if (!away && nodes.length > 0) recenter();
    // Fit on layout changes, not on every render.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [positions, away]);

  // A path chip was clicked: pan to its node. `away` stops auto-fitting, so the view stays there.
  useEffect(() => {
    if (focus === null || !positions.has(focus.ref)) return;
    void fitView({ nodes: [{ id: focus.ref }], padding: 1.2, maxZoom: 1.25, duration: reducedMotion ? 0 : 300 });
    // Only a new focus request pans.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [focus]);

  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      const target = event.target as HTMLElement | null;
      if (event.key.toLowerCase() !== "f" || event.ctrlKey || event.metaKey || event.altKey) return;
      if (target && /^(input|textarea|select)$/i.test(target.tagName)) return;
      returnHome();
      recenter();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [recenter, returnHome]);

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
        onNodesChange={(changes) => {
          // The nodes are controlled: a click or Enter on a node arrives here as a "select" change.
          // A click lists the old node's deselect and the new node's select in node order, so the
          // batch is read as a whole: a select wins over a deselect, whatever the order.
          let next: string | null | undefined;
          for (const change of changes) {
            if (change.type !== "select") continue;
            if (change.selected) {
              const picked = nodes.find((n) => n.id === change.id);
              if (picked?.type === "concept") next = change.id;
            } else if (change.id === selected && next === undefined) next = null;
          }
          if (next !== undefined) onSelect?.(next);
        }}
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
      {away && (
        <Button
          variant="outline"
          size="sm"
          className="absolute bottom-3 left-3 z-10"
          onClick={() => {
            returnHome();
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
