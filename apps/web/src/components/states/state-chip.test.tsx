import { render, screen } from "@testing-library/react";
import { describe, expect, test } from "vitest";

import { StateChip } from "@/components/states/state-chip";
import { conceptLabel } from "@/components/map/concept-node";
import { STATE_LABEL, type ConceptState } from "@/lib/states";

const STATES: ConceptState[] = ["unknown", "learning", "fading", "learned"];

describe("StateChip", () => {
  test.each(STATES)("names the %s state in its own words", (state) => {
    render(<StateChip state={state} />);
    expect(screen.getByTestId("state-chip")).toHaveAttribute("data-state", state);
    expect(screen.getByTestId("state-chip")).toHaveTextContent(STATE_LABEL[state]);
  });

  test("shows the Misconception pill only while a flag is open", () => {
    const { rerender } = render(<StateChip state="learning" />);
    expect(screen.queryByTestId("misconception-pill")).toBeNull();
    rerender(<StateChip state="learning" misconception />);
    expect(screen.getByTestId("misconception-pill")).toHaveTextContent("Misconception");
  });

  test("a second chip on the same screen can take its own test id", () => {
    render(<StateChip state="fading" testId="panel-state-chip" />);
    expect(screen.getByTestId("panel-state-chip")).toHaveTextContent("Fading");
    expect(screen.queryByTestId("state-chip")).toBeNull();
  });
});

describe("conceptLabel for the four states", () => {
  const base = { name: "Loops", incomplete: false, onPath: false, next: false };

  test.each(STATES)("reads the %s state", (state) => {
    expect(conceptLabel({ ...base, knowledge: state })).toBe(`Loops, ${STATE_LABEL[state]}`);
  });

  test("names an open misconception after the state", () => {
    expect(conceptLabel({ ...base, knowledge: "learning", misconception: true, onPath: true })).toBe(
      "Loops, Learning, misconception open, on the learning path",
    );
  });
});
