import { type Edge, type EdgeProps, getBezierPath } from "@xyflow/react";
import { memo } from "react";

import { useFirstShow } from "@/components/map/first-show";

export type PrerequisiteEdgeType = Edge<{ seen?: Set<string>; [key: string]: unknown }, "prerequisite">;

/** A `prerequisite_of` edge: 1.5px, draws itself (300 ms) the first time it appears. */
function PrerequisiteEdgeView({ id, data, sourceX, sourceY, targetX, targetY, sourcePosition, targetPosition }: EdgeProps<PrerequisiteEdgeType>) {
  const [path] = getBezierPath({ sourceX, sourceY, targetX, targetY, sourcePosition, targetPosition });
  const drawing = useFirstShow(data?.seen, id);
  return (
    <path
      id={id}
      d={path}
      pathLength={1}
      fill="none"
      className={drawing ? "map-edge-draw stroke-edge" : "stroke-edge"}
      strokeWidth={1.5}
      markerEnd="url(#map-arrow)"
    />
  );
}

export const PrerequisiteEdge = memo(PrerequisiteEdgeView);

/** The arrowhead the edges point with, defined once next to the canvas. */
export function EdgeMarkers() {
  return (
    <svg aria-hidden width="0" height="0" className="absolute">
      <defs>
        <marker id="map-arrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">
          <path d="M 0 0 L 10 5 L 0 10 z" className="fill-edge" />
        </marker>
      </defs>
    </svg>
  );
}
