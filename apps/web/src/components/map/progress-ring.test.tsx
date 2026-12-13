import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { ProgressRing } from "@/components/map/progress-ring";
import { conceptLabel } from "@/components/map/concept-node";

describe("progress ring", () => {
  it("is a progress indicator named for what it shows", () => {
    render(<ProgressRing />);
    const ring = screen.getByRole("progressbar", { name: "Adding depth" });
    expect(ring).toHaveClass("animate-spin", "motion-reduce:animate-none");
  });

  it("says in the node's label that depth is being added", () => {
    const label = conceptLabel({ name: "Limits", knowledge: "unknown", incomplete: false, onPath: false, next: false, extending: true });
    expect(label).toBe("Limits, Unknown, adding depth");
  });
});
