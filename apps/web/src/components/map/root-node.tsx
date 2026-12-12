import { Handle, type Node, type NodeProps, Position } from "@xyflow/react";
import { memo } from "react";

import { useFirstShow } from "@/components/map/first-show";

export type RootData = {
  name: string;
  incomplete: boolean;
  delay: number;
  /** Opens the topic summary. Absent while the map is still building. */
  onOpen?: () => void;
  /** The canvas's one tab stop: the button joins the tab order only here. Default true. */
  tabStop?: boolean;
  /** The canvas's record of nodes already drawn: the entrance plays only on the first draw. */
  seen?: Set<string>;
  [key: string]: unknown;
};
export type RootFlowNode = Node<RootData, "root">;

function RootNodeView({ id, data }: NodeProps<RootFlowNode>) {
  const entering = useFirstShow(data.seen, id);
  return (
    <div
      role="group"
      aria-label={`${data.name}, topic${data.incomplete ? ", incomplete" : ""}`}
      data-testid="root-node"
      data-incomplete={data.incomplete || undefined}
      style={{ animationDelay: `${data.delay}ms` }}
      className={`${entering ? "map-node-in " : ""}flex h-[60px] w-[188px] items-center justify-center rounded-xl bg-foreground px-4 font-display text-node-label-root text-background ${
        data.incomplete ? "border-[1.5px] border-dotted border-background" : ""
      }`}
    >
      <Handle type="target" position={Position.Left} className="map-handle" isConnectable={false} />
      {data.onOpen ? (
        <button
          type="button"
          onClick={data.onOpen}
          aria-label={`${data.name}, open topic summary`}
          tabIndex={data.tabStop === false ? -1 : undefined}
          className="truncate rounded focus-visible:outline-2 focus-visible:outline-offset-4 focus-visible:outline-background"
        >
          {data.name}
        </button>
      ) : (
        <span className="truncate">{data.name}</span>
      )}
    </div>
  );
}

export const RootNode = memo(RootNodeView);
