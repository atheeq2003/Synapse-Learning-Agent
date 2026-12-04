import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, test, vi } from "vitest";

import { EverythingKnown, PathRail } from "@/components/map/path-rail";
import { INITIAL_STATE, type MapState } from "@/lib/map/reducer";

const n = (ref: string, name: string) => ({ ref, name, description: "", depth: 1 });
const state: MapState = {
  ...INITIAL_STATE,
  status: "done",
  nodes: [n("root", "Neural networks"), n("lin", "Linear algebra"), n("der", "Derivatives"), n("chain", "Chain rule")],
};

describe("PathRail", () => {
  test("lists the path in the order the API sent, marking only the first as Start here", () => {
    render(<PathRail state={state} path={["lin", "der", "chain"]} onFocus={() => undefined} />);
    const chips = screen.getAllByTestId("path-chip");
    expect(chips.map((chip) => chip.textContent)).toEqual(["Linear algebra", "Derivatives", "Chain rule"]);
    expect(screen.getAllByText("Start here")).toHaveLength(1);
    expect(chips[0]).toHaveAttribute("data-current", "true");
    expect(chips[1]).not.toHaveAttribute("data-current");
    expect(chips[1]).toHaveAccessibleName("Derivatives, step 2 of 3");
    expect(within(screen.getByRole("navigation", { name: "Learning path" })).getAllByRole("button")).toHaveLength(3);
  });

  test("a chip click pans to its node", async () => {
    const onFocus = vi.fn();
    render(<PathRail state={state} path={["lin", "der"]} onFocus={onFocus} />);
    await userEvent.click(screen.getByRole("button", { name: /Derivatives/ }));
    expect(onFocus).toHaveBeenCalledWith("der", expect.any(HTMLElement));
  });
});

describe("EverythingKnown", () => {
  test("says everything is known and offers Start and Reveal", async () => {
    const onStart = vi.fn();
    const onReveal = vi.fn();
    render(<EverythingKnown topic="Neural networks" canReveal onStart={onStart} onReveal={onReveal} />);
    expect(screen.getByText("Everything known")).toBeInTheDocument();
    expect(screen.getByText("You already know every prerequisite here.")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Start Neural networks" }));
    await userEvent.click(screen.getByRole("button", { name: "Reveal known concepts" }));
    expect(onStart).toHaveBeenCalledOnce();
    expect(onReveal).toHaveBeenCalledOnce();
  });

  test("leaves out Reveal when there is nothing to reveal", () => {
    render(<EverythingKnown topic="X" canReveal={false} onStart={() => undefined} onReveal={() => undefined} />);
    expect(screen.queryByRole("button", { name: "Reveal known concepts" })).toBeNull();
  });
});
