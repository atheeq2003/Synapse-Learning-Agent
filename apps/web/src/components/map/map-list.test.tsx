import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, test, vi } from "vitest";

import { MapList } from "@/components/map/map-list";
import { INITIAL_STATE, type MapNodeView, type MapState } from "@/lib/map/reducer";

const node = (ref: string, depth: number): MapNodeView => ({ ref, name: ref.toUpperCase(), description: "", depth });
const done = (over: Partial<MapState> = {}): MapState => ({
  ...INITIAL_STATE,
  nodes: [node("root", 0), node("a", 1), node("b", 2)],
  status: "done",
  source: "live",
  path: ["b", "a"],
  knowledge: {
    a: { conceptId: "c-a", state: "learning", visible: true, revealable: false },
    b: { conceptId: "c-b", state: "learned", visible: true, revealable: false, score: 0.42 },
  },
  ...over,
});

describe("MapList", () => {
  test("lists the path with step numbers and the rest after it, with states", () => {
    render(<MapList state={done()} path={["b", "a"]} onAction={() => undefined} onOpenRoot={() => undefined} />);
    const rows = screen.getAllByTestId("list-row");
    expect(rows).toHaveLength(2);
    expect(within(rows[0]!).getByTestId("list-step")).toHaveTextContent("Step 1");
    expect(within(rows[0]!).getByTestId("list-step")).toHaveTextContent("start here");
    expect(within(rows[1]!).getByTestId("list-step")).toHaveTextContent("Step 2");
    expect(rows[0]).toHaveAttribute("data-knowledge", "learned");
    expect(within(rows[0]!).getByTestId("list-state")).toHaveTextContent("Learned 0.42");
  });

  test("a concept that is not on the path has no step number", () => {
    const state = done({ path: ["a"] });
    render(<MapList state={state} path={["a"]} onAction={() => undefined} />);
    const rows = screen.getAllByTestId("list-row");
    expect(rows[1]).not.toHaveAttribute("data-path");
    expect(within(rows[1]!).queryByTestId("list-step")).toBeNull();
  });

  test("the row actions report the concept and the action", async () => {
    const onAction = vi.fn();
    render(<MapList state={done()} path={["b", "a"]} onAction={onAction} />);
    await userEvent.click(screen.getByRole("button", { name: /^A, Learning/ }));
    expect(onAction).toHaveBeenLastCalledWith("a", "open");
    await userEvent.click(screen.getByRole("button", { name: "I know this: A" }));
    expect(onAction).toHaveBeenLastCalledWith("a", "know");
    await userEvent.click(screen.getByRole("button", { name: "I don't know this: B" }));
    expect(onAction).toHaveBeenLastCalledWith("b", "dontKnow");
  });

  test("the score opens the explainer from its chip", async () => {
    const onAction = vi.fn();
    render(<MapList state={done()} path={["b", "a"]} onAction={onAction} />);
    await userEvent.click(screen.getByRole("button", { name: /why this score\?/i }));
    expect(onAction).toHaveBeenCalledWith("b", "score");
  });

  test("actions are off until the map is stored", () => {
    render(<MapList state={done({ status: "building" })} path={null} onAction={() => undefined} />);
    expect(screen.getByRole("button", { name: "I know this: A" })).toBeDisabled();
    expect(screen.getByRole("button", { name: /^A, Learning/ })).toBeDisabled();
  });

  test("the topic summary opens from the top of the list once the map is stored", async () => {
    const onOpenRoot = vi.fn();
    render(<MapList state={done()} path={["b", "a"]} onAction={() => undefined} onOpenRoot={onOpenRoot} />);
    await userEvent.click(screen.getByRole("button", { name: "ROOT, open topic summary" }));
    expect(onOpenRoot).toHaveBeenCalledOnce();
  });

  test("the selected concept is marked as the current one", () => {
    render(<MapList state={done()} path={["b", "a"]} selected="a" onAction={() => undefined} />);
    const current = screen.getAllByRole("button").find((button) => button.getAttribute("aria-current") === "true");
    expect(current).toHaveTextContent("A");
  });

  test("says so when there is nothing to list", () => {
    render(<MapList state={done({ nodes: [node("root", 0)], path: [] })} path={[]} onAction={() => undefined} />);
    expect(screen.getByText("No concepts to list.")).toBeInTheDocument();
  });
});
