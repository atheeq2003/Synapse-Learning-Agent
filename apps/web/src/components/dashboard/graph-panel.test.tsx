import { fireEvent, render, screen } from "@testing-library/react";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, test, vi } from "vitest";

import type { GraphCluster } from "@/lib/api";

const nav = vi.hoisted(() => ({ push: vi.fn() }));
vi.mock("next/navigation", () => ({ useRouter: () => ({ push: nav.push }) }));

// React Flow measures the DOM and needs a real canvas, which jsdom does not have. The mock keeps
// what the panel controls: the nodes it sends, and the click handler it wires up.
type FlowNode = { id: string; type?: string; data: { name?: string; onOpenScore?: () => void } };
type FlowProps = {
  nodes: FlowNode[];
  onNodeClick?: (event: unknown, node: FlowNode) => void;
};
vi.mock("@xyflow/react", async (original) => ({
  ...(await original<typeof import("@xyflow/react")>()),
  ReactFlow: ({ nodes, onNodeClick }: FlowProps): ReactNode => (
    <div data-testid="flow">
      {nodes.map((node) => (
        <div
          key={node.id}
          className="react-flow__node"
          data-id={node.id}
          onClick={() => onNodeClick?.({}, node)}
        >
          <span>{node.data.name ?? node.id}</span>
          {node.data.onOpenScore ? (
            <button
              type="button"
              onClick={(event) => {
                // As the real node does: the score click must not also open the concept.
                event.stopPropagation();
                node.data.onOpenScore?.();
              }}
            >
              Explain {node.data.name}
            </button>
          ) : null}
        </div>
      ))}
    </div>
  ),
}));

import { GraphPanel } from "./graph-panel";

const TOPIC = "11111111-1111-4111-8111-111111111111";
const OTHER = "22222222-2222-4222-8222-222222222222";
const ATTENTION = "33333333-3333-4333-8333-333333333333";
const SOFTMAX = "44444444-4444-4444-8444-444444444444";
const CALCULUS = "55555555-5555-4555-8555-555555555555";

const CLUSTERS: GraphCluster[] = [
  {
    topic_id: TOPIC,
    name: "Transformers",
    concepts: [
      { concept_id: ATTENTION, name: "Attention", state: "learned", score: 0.8 },
      { concept_id: SOFTMAX, name: "Softmax", state: "learning", score: null },
    ],
  },
  {
    topic_id: OTHER,
    name: "Calculus",
    concepts: [{ concept_id: CALCULUS, name: "Limits", state: "fading", score: null }],
  },
];

function flowRoot(): HTMLElement {
  // The keyboard handler sits on the wrapper that holds the flow.
  const root = screen.getByTestId("flow").parentElement;
  if (root === null) throw new Error("the flow has no wrapper");
  return root;
}

beforeEach(() => {
  nav.push.mockReset();
});

describe("GraphPanel", () => {
  test("with no concept yet it says the graph appears once a map is ready", () => {
    render(<GraphPanel clusters={[{ topic_id: TOPIC, name: "Transformers", concepts: [] }]} />);
    expect(screen.getByText(/Your graph appears when/)).toBeVisible();
    expect(screen.queryByRole("region", { name: "Knowledge graph" })).not.toBeInTheDocument();
  });

  test("draws every concept across the topics under a titled region", () => {
    render(<GraphPanel clusters={CLUSTERS} />);
    expect(screen.getByRole("region", { name: "Knowledge graph" })).toBeVisible();
    expect(screen.getByText("Attention")).toBeVisible();
    expect(screen.getByText("Softmax")).toBeVisible();
    expect(screen.getByText("Limits")).toBeVisible();
    expect(screen.getByText("Transformers")).toBeVisible();
  });

  test("a click on a concept opens it in its own topic's tutor", () => {
    render(<GraphPanel clusters={CLUSTERS} />);
    fireEvent.click(screen.getByText("Limits"));
    expect(nav.push).toHaveBeenCalledWith(`/topics/${OTHER}?concept=${CALCULUS}`);
  });

  test("a click on a topic's name does nothing", () => {
    render(<GraphPanel clusters={CLUSTERS} />);
    fireEvent.click(screen.getByText("Transformers"));
    expect(nav.push).not.toHaveBeenCalled();
  });

  test("Enter on a focused concept opens it, and other keys do nothing", () => {
    render(<GraphPanel clusters={CLUSTERS} />);
    const softmax = document.querySelector(`.react-flow__node[data-id="${SOFTMAX}"]`);
    if (!(softmax instanceof HTMLElement)) throw new Error("the concept node is missing");

    fireEvent.keyDown(softmax, { key: "a" });
    expect(nav.push).not.toHaveBeenCalled();

    fireEvent.keyDown(softmax, { key: "Enter" });
    expect(nav.push).toHaveBeenCalledWith(`/topics/${TOPIC}?concept=${SOFTMAX}`);
  });

  test("Enter on a topic name, or outside any node, does not open anything", () => {
    render(<GraphPanel clusters={CLUSTERS} />);
    const header = document.querySelector('.react-flow__node[data-id^="cluster:"]');
    if (!(header instanceof HTMLElement)) throw new Error("the topic header is missing");

    fireEvent.keyDown(header, { key: "Enter" });
    fireEvent.keyDown(flowRoot(), { key: "Enter" });
    expect(nav.push).not.toHaveBeenCalled();
  });

  test("the score opens the score explainer, not the tutor", () => {
    render(<GraphPanel clusters={CLUSTERS} />);
    fireEvent.click(screen.getByRole("button", { name: "Explain Attention" }));
    expect(nav.push).toHaveBeenCalledTimes(1);
    expect(nav.push).toHaveBeenCalledWith(`/topics/${TOPIC}?concept=${ATTENTION}&explain=1`);
  });
});
