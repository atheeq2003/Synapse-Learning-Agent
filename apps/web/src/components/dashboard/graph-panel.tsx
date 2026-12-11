"use client";

import { type Node, type NodeProps, type NodeTypes, ReactFlow } from "@xyflow/react";
import { useRouter } from "next/navigation";
import { type KeyboardEvent, useMemo } from "react";

import { ConceptNode, type ConceptFlowNode, type ConceptData } from "@/components/map/concept-node";
import type { GraphCluster } from "@/lib/api";
import { clusterLayout, conceptHref } from "@/lib/dashboard/dashboard";

type ClusterData = { name: string };
type ClusterFlowNode = Node<ClusterData, "cluster">;

/** A topic's name above its block of concepts. It is not a control. */
function ClusterLabel({ data }: NodeProps<ClusterFlowNode>) {
  return <h3 className="font-display text-sm text-muted-foreground">{data.name}</h3>;
}

const NODE_TYPES: NodeTypes = { concept: ConceptNode, cluster: ClusterLabel };

/**
 * Every concept the learner holds, across topics, drawn with the map's concept node and clustered
 * by topic. There is no learning path glow here. A click (or Enter on a focused node) opens the
 * concept in its topic's tutor; the score opens the score explainer. The API sent the states.
 */
export function GraphPanel({ clusters }: { clusters: GraphCluster[] }) {
  const router = useRouter();
  const layout = useMemo(() => clusterLayout(clusters), [clusters]);
  const topicOf = useMemo(
    () => new Map(layout.concepts.map((c) => [c.conceptId, c.topicId])),
    [layout],
  );

  const nodes = useMemo<(ConceptFlowNode | ClusterFlowNode)[]>(() => {
    const headers: ClusterFlowNode[] = layout.headers.map((header) => ({
      id: `cluster:${header.topicId}`,
      type: "cluster",
      position: { x: header.x, y: header.y },
      data: { name: header.name },
      width: header.width,
      height: header.height,
      selectable: false,
      draggable: false,
      focusable: false,
      connectable: false,
    }));
    const concepts: ConceptFlowNode[] = layout.concepts.map((placed) => {
      const explain = () => router.push(conceptHref(placed.topicId, placed.conceptId, true));
      const data: ConceptData = {
        name: placed.name,
        description: "",
        knowledge: placed.state,
        score: placed.score,
        onOpenScore: explain,
        incomplete: false,
        onPath: false,
        next: false,
        pruned: false,
        pathDelay: 0,
        delay: 0,
      };
      return {
        id: placed.conceptId,
        type: "concept",
        position: { x: placed.x, y: placed.y },
        data,
        width: placed.width,
        height: placed.height,
        draggable: false,
        connectable: false,
      };
    });
    return [...headers, ...concepts];
  }, [layout, router]);

  function learn(conceptId: string) {
    const topicId = topicOf.get(conceptId);
    if (topicId !== undefined) router.push(conceptHref(topicId, conceptId));
  }

  // Enter on a focused node opens it, as a click does.
  function onKeyDown(event: KeyboardEvent<HTMLDivElement>) {
    if (event.key !== "Enter") return;
    const node = (event.target as HTMLElement).closest<HTMLElement>(".react-flow__node[data-id]");
    const id = node?.dataset.id;
    if (id !== undefined && !id.startsWith("cluster:")) learn(id);
  }

  if (layout.concepts.length === 0) {
    return (
      <p className="text-muted-foreground">
        Your graph appears when a topic&apos;s map is ready.
      </p>
    );
  }

  return (
    <section aria-labelledby="graph-title" className="space-y-3">
      <h2 id="graph-title" className="text-lg font-medium">
        Knowledge graph
      </h2>
      <div
        className="h-[min(65vh,560px)] min-h-[360px] overflow-hidden rounded-lg border border-border bg-canvas"
        onKeyDown={onKeyDown}
      >
        <ReactFlow
          nodes={nodes}
          edges={[]}
          nodeTypes={NODE_TYPES}
          fitView
          nodesDraggable={false}
          nodesConnectable={false}
          minZoom={0.1}
          maxZoom={1.5}
          onNodeClick={(_, node) => {
            if (node.type === "concept") learn(node.id);
          }}
          aria-label="Knowledge graph of every concept you hold"
        />
      </div>
    </section>
  );
}
