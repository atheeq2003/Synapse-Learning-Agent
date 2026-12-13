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
import { type KeyboardEvent as ReactKeyboardEvent, type RefObject, useCallback, useEffect, useMemo, useRef, useState } from "react";
import "@xyflow/react/dist/style.css";

import { ConceptNode, type ConceptFlowNode } from "@/components/map/concept-node";
import { EdgeMarkers, PrerequisiteEdge, type PrerequisiteEdgeType } from "@/components/map/prerequisite-edge";
import { NodeMenu } from "@/components/map/node-menu";
import { RootNode, type RootFlowNode } from "@/components/map/root-node";
import { Button } from "@/components/ui/button";
import { type NodeAction, type NodeActionKind, ROOT_ACTIONS, conceptActions } from "@/lib/map/actions";
import { LARGE_MAP, enterDelay } from "@/lib/map/announce";
import { type Direction, directionOf, nearestNode, type Point } from "@/lib/map/keyboard";
import { type LayoutWorker } from "@/lib/map/layout";
import { createLongPress } from "@/lib/map/long-press";
import { PATH_STEP_MS } from "@/lib/map/personal";
import { type MapState, drawableEdges, rootRef } from "@/lib/map/reducer";
import { useLayout } from "@/lib/map/use-layout";
import { showsScore } from "@/lib/states";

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
  /** Concepts whose "More depth" is running: each shows a progress ring. */
  extending?: ReadonlySet<string>;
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
  /** An action picked from the node menu or made with a key ("K", "U"). Only the page acts on it. */
  onAction?: (ref: string, kind: NodeActionKind) => void;
  /** `Esc` with no panel open: focus leaves the canvas. */
  onLeave?: () => void;
};

/** The node a DOM element belongs to, or null when it is not inside a node. */
function nodeIdOf(element: Element | null): string | null {
  return element?.closest<HTMLElement>(".react-flow__node")?.dataset.id ?? null;
}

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

/**
 * Marks the container when a large map is zoomed out past the label size. It reads the zoom here,
 * not in the canvas, so a pan or zoom frame does not re-render the whole canvas.
 */
function LowZoomFlag({ target, large }: { target: RefObject<HTMLDivElement | null>; large: boolean }) {
  const { zoom } = useViewport();
  useEffect(() => {
    const el = target.current;
    if (el === null) return;
    if (large && zoom < LABEL_ZOOM) el.setAttribute("data-low-zoom", "true");
    else el.removeAttribute("data-low-zoom");
  }, [target, large, zoom]);
  return null;
}

export function MapCanvas(props: CanvasProps) {
  return (
    <ReactFlowProvider>
      <Canvas {...props} />
    </ReactFlowProvider>
  );
}

function Canvas({ state, reducedMotion, createWorker, reveal = false, focus = null, onOpenRoot, onSelect, selected = null, chips, leaving, unfold, arrivals, onOpenScore, extending, onAction, onLeave }: CanvasProps) {
  const positions = useLayout(state, createWorker);
  const { fitView, getNodes, getViewport, setCenter, zoomIn, zoomOut } = useReactFlow();
  // Nodes and edges drawn so far: a part panned back into view does not replay its entrance.
  const [seen] = useState(() => new Set<string>());
  const container = useRef<HTMLDivElement>(null);
  const [menu, setMenu] = useState<{ ref: string; x: number; y: number } | null>(null);
  // A long press opens the menu; the click its release sends is dropped.
  const dropClick = useRef(false);
  const [moved, setMoved] = useState(false);
  // The last path-chip pan the learner has returned from. A newer pan leaves the view "away".
  const [homeSeq, setHomeSeq] = useState(0);
  const away = moved || (focus !== null && focus.seq > homeSeq);
  const returnHome = useCallback(() => {
    setMoved(false);
    setHomeSeq(focus?.seq ?? 0);
  }, [focus]);
  const large = state.nodes.length > LARGE_MAP;
  const root = rootRef(state);
  const incomplete = state.status === "failed";
  const snapshot = state.source === "snapshot";

  const path = state.status === "done" ? state.path : null;
  // The one node Tab stops on (the canvas is a single tab stop): the next node, else the root.
  const entry = [path?.[0], root].find((ref) => ref !== undefined && ref !== null && state.nodes.some((node) => node.ref === ref)) ?? null;

  const nodes = useMemo<FlowNode[]>(() => {
    const out: FlowNode[] = [];
    const steps = new Map((path ?? []).map((ref, index) => [ref, index]));
    state.nodes.forEach((node, index) => {
      const position = positions.get(node.ref);
      if (position === undefined) return;
      const delay = enterDelay(index, snapshot);
      if (node.ref === root) {
        out.push({
          id: node.ref,
          type: "root",
          position,
          draggable: false,
          domAttributes: { tabIndex: node.ref === entry ? 0 : -1 },
          data: { name: node.name, incomplete, delay, seen, onOpen: state.status === "done" ? onOpenRoot : undefined, tabStop: node.ref === entry },
        });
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
        domAttributes: { tabIndex: node.ref === entry ? 0 : -1 },
        data: {
          tabStop: node.ref === entry,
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
          seen,
          chip: chips?.[node.ref],
          leaving: leavingOffset(node.ref, leaving, positions),
          unfold: unfold?.[node.ref],
          arrival: arrivals?.[node.ref],
          extending: extending?.has(node.ref) ?? false,
        },
      });
    });
    return out;
  }, [state.nodes, state.knowledge, state.status, path, positions, root, incomplete, snapshot, reveal, onOpenRoot, chips, selected, leaving, unfold, arrivals, onOpenScore, entry, seen, extending]);

  const edges = useMemo<PrerequisiteEdgeType[]>(
    () =>
      drawableEdges(state)
        .filter((edge) => positions.has(edge.src) && positions.has(edge.dst))
        // Edges are drawn, not used: they are neither focusable nor selectable (the list announces them).
        .map((edge) => ({ id: edge.id, source: edge.src, target: edge.dst, type: "prerequisite" as const, focusable: false, selectable: false, data: { seen } })),
    [state, positions, seen],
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

  const nodeElement = useCallback(
    (ref: string): HTMLElement | null => container.current?.querySelector<HTMLElement>(`.react-flow__node[data-id="${CSS.escape(ref)}"]`) ?? null,
    [],
  );

  // Menu position is measured from the canvas's top-left corner.
  const openMenuAt = useCallback((ref: string, clientX: number, clientY: number) => {
    const box = container.current?.getBoundingClientRect();
    if (box === undefined) return;
    setMenu({ ref, x: clientX - box.left, y: clientY - box.top });
  }, []);

  const openMenuForNode = useCallback(
    (ref: string) => {
      const el = nodeElement(ref);
      if (el === null) return;
      const rect = el.getBoundingClientRect();
      openMenuAt(ref, rect.left + rect.width / 2, rect.bottom);
    },
    [nodeElement, openMenuAt],
  );

  // A large map draws only the nodes on screen, so a node the arrow key reaches may not be drawn
  // yet: it is focused once the pan has drawn it (see the effect below).
  const pendingFocus = useRef<string | null>(null);
  useEffect(() => {
    const ref = pendingFocus.current;
    if (ref === null) return;
    const el = nodeElement(ref);
    if (el === null) return;
    pendingFocus.current = null;
    el.focus({ preventScroll: true });
  });

  // Arrow keys: focus the nearest node in that direction and keep it on screen.
  const focusNode = useCallback(
    (ref: string) => {
      const node = getNodes().find((candidate) => candidate.id === ref);
      const box = container.current?.getBoundingClientRect();
      if (node === undefined || box === undefined) return;
      const el = nodeElement(ref);
      if (el !== null) {
        pendingFocus.current = null;
        el.focus({ preventScroll: true });
      } else {
        pendingFocus.current = ref;
      }
      const cx = node.position.x + (node.measured?.width ?? 0) / 2;
      const cy = node.position.y + (node.measured?.height ?? 0) / 2;
      const view = getViewport();
      const sx = cx * view.zoom + view.x;
      const sy = cy * view.zoom + view.y;
      if (sx < 0 || sy < 0 || sx > box.width || sy > box.height) {
        setMoved(true);
        pendingFocus.current = ref;
        void setCenter(cx, cy, { zoom: view.zoom, duration: reducedMotion ? 0 : 200 });
      }
    },
    [nodeElement, getNodes, getViewport, setCenter, reducedMotion],
  );

  const moveFocus = useCallback(
    (from: string, direction: Direction) => {
      const points: Point[] = getNodes().map((node) => ({
        ref: node.id,
        x: node.position.x + (node.measured?.width ?? 0) / 2,
        y: node.position.y + (node.measured?.height ?? 0) / 2,
      }));
      const origin = points.find((point) => point.ref === from);
      const next = origin === undefined ? null : nearestNode(origin, points, direction);
      if (next !== null) focusNode(next);
    },
    [getNodes, focusNode],
  );

  const menuItems = (ref: string): NodeAction[] => {
    if (ref === root) return [...ROOT_ACTIONS];
    const known = state.knowledge[ref];
    return conceptActions(known?.score != null && showsScore(known.state));
  };

  // A touch held on a node opens its menu, as a right-click does.
  const [longPress] = useState(() => createLongPress());
  useEffect(() => () => longPress.cancel(), [longPress]);

  const onKeyDown = (event: ReactKeyboardEvent<HTMLDivElement>) => {
    // A key press is not the release of a long press: the drop is for that click only.
    dropClick.current = false;
    const box = container.current;
    const target = event.target as HTMLElement;
    // Keys from the menu (a portal) and modifier chords are not the canvas's.
    if (box === null || !box.contains(target) || event.ctrlKey || event.metaKey || event.altKey) return;
    const ref = nodeIdOf(target);
    const direction = directionOf(event.key);
    if (direction !== null && ref !== null) {
      event.preventDefault();
      moveFocus(ref, direction);
      return;
    }
    if (event.key === "+" || event.key === "=") {
      event.preventDefault();
      setMoved(true);
      void zoomIn({ duration: reducedMotion ? 0 : 150 });
      return;
    }
    if (event.key === "-" || event.key === "_") {
      event.preventDefault();
      setMoved(true);
      void zoomOut({ duration: reducedMotion ? 0 : 150 });
      return;
    }
    if (ref !== null && ((event.key === "F10" && event.shiftKey) || event.key === "ContextMenu")) {
      event.preventDefault();
      openMenuForNode(ref);
      return;
    }
    const key = event.key.toLowerCase();
    if (ref !== null && ref !== root && state.status === "done" && (key === "k" || key === "u")) {
      // Handled here, so the panel's own window listener does not also act on the same press.
      event.preventDefault();
      event.stopPropagation();
      onAction?.(ref, key === "k" ? "know" : "dontKnow");
    }
  };

  // Esc with no panel open leaves the canvas. It is handled before the nodes see it (capture), so
  // a node's own Escape handling does not also drop focus. With a panel open, Esc is left alone:
  // the panel closes first.
  const onKeyDownCapture = (event: ReactKeyboardEvent<HTMLDivElement>) => {
    const box = container.current;
    if (event.key !== "Escape" || selected !== null || box === null || !box.contains(event.target as Node)) return;
    event.preventDefault();
    event.stopPropagation();
    onLeave?.();
  };

  return (
    <div
      ref={container}
      className="map-canvas relative h-full min-h-[360px] overflow-hidden rounded-lg border border-border bg-canvas"
      data-reduced-motion={reducedMotion || undefined}
      data-testid="map-canvas"
      onKeyDown={onKeyDown}
      onKeyDownCapture={onKeyDownCapture}
      onPointerDown={(event) => {
        dropClick.current = false;
        if (event.pointerType !== "touch") return;
        const ref = nodeIdOf(event.target as HTMLElement);
        if (ref !== null) {
          longPress.start({ ref, clientX: event.clientX, clientY: event.clientY }, (press) =>
            openMenuAt(press.ref, press.clientX, press.clientY),
          );
        }
      }}
      onPointerMove={(event) => longPress.move(event.clientX, event.clientY)}
      onPointerUp={() => {
        if (longPress.release()) dropClick.current = true;
      }}
      onPointerCancel={() => longPress.cancel()}
      onClickCapture={(event) => {
        // The release of a long press is not a click: the node stays as it was.
        if (!dropClick.current) return;
        dropClick.current = false;
        event.stopPropagation();
        event.preventDefault();
      }}
    >
      <EdgeMarkers />
      <ReactFlow
        nodes={nodes}
        edges={edges}
        nodeTypes={NODE_TYPES}
        edgeTypes={EDGE_TYPES}
        nodesDraggable={false}
        nodesConnectable={false}
        edgesFocusable={false}
        // The canvas pans to a node it focuses (see focusNode); React Flow's own pan on focus would fight it.
        autoPanOnNodeFocus={false}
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
        onNodeContextMenu={(event, node) => {
          event.preventDefault();
          openMenuAt(node.id, event.clientX, event.clientY);
        }}
        onMoveStart={(event) => {
          // A move with no event is our own fit; only the learner's pan or zoom stops auto-fit.
          if (event) setMoved(true);
        }}
        aria-label="Prerequisite map"
      >
        <Background gap={24} />
        <LowZoomFlag target={container} large={large} />
        {large && <MiniMap pannable zoomable ariaLabel="Map overview" />}
      </ReactFlow>
      {menu !== null && (
        <NodeMenu
          x={menu.x}
          y={menu.y}
          items={menuItems(menu.ref)}
          disabled={state.status !== "done"}
          onPick={(kind) => {
            setMenu(null);
            onAction?.(menu.ref, kind);
          }}
          onClose={() => setMenu(null)}
          onRestoreFocus={() => nodeElement(menu.ref)?.focus({ preventScroll: true })}
        />
      )}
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
