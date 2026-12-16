import { render, screen, within } from "@testing-library/react";
import { describe, expect, test } from "vitest";

import { DemoTour, guidedTitle } from "@/components/dashboard/demo-tour";
import type { GuidedStep } from "@/lib/api";

const TOPIC = "11111111-1111-4111-8111-111111111111";
const TRANSFORMERS = "33333333-3333-4333-8333-333333333333";
const RNN = "44444444-4444-4444-8444-444444444444";

const RELATE: GuidedStep = {
  kind: "relate",
  topic_id: TOPIC,
  concept_id: RNN,
  concept_name: "RNN",
};
const STEPS: GuidedStep[] = [
  {
    kind: "refresh",
    topic_id: TOPIC,
    concept_id: TRANSFORMERS,
    concept_name: "Transformers",
  },
  RELATE,
];

describe("DemoTour", () => {
  test("shows the two guided cards with their copy", () => {
    render(<DemoTour steps={STEPS} />);
    const list = screen.getByRole("list");
    const links = within(list).getAllByRole("link");
    expect(links.map((link) => link.textContent)).toEqual([
      "See a weak-prerequisite refresh (Transformers)",
      "See a relate explanation (RNN → earlier thread)",
    ]);
  });

  test("each card opens its concept on its topic's map", () => {
    render(<DemoTour steps={STEPS} />);
    const [refresh, relate] = screen.getAllByRole("link");
    expect(refresh).toHaveAttribute(
      "href",
      `/topics/${TOPIC}?concept=${TRANSFORMERS}`,
    );
    expect(relate).toHaveAttribute("href", `/topics/${TOPIC}?concept=${RNN}`);
  });

  test("a learner who has no guided cards sees nothing", () => {
    const { container } = render(<DemoTour steps={[]} />);
    expect(container).toBeEmptyDOMElement();
  });

  test("the relate card's title is fixed, whatever concept the API names", () => {
    expect(guidedTitle({ ...RELATE, concept_name: "Other" })).toBe(
      "See a relate explanation (RNN → earlier thread)",
    );
  });
});
