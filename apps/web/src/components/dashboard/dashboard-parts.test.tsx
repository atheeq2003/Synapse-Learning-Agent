import { render, screen } from "@testing-library/react";
import { describe, expect, test } from "vitest";

import { NextSteps, PendingGrades, TopicProgress, weekday } from "@/components/dashboard/dashboard-parts";
import type { Dashboard, NextStep, PendingGrade } from "@/lib/api";

const TOPIC = "11111111-1111-4111-8111-111111111111";
const CONCEPT = "33333333-3333-4333-8333-333333333333";
const GRADE = "44444444-4444-4444-8444-444444444444";

type Topic = Dashboard["topics"][number];

const TOPIC_ROW: Topic = {
  topic_id: TOPIC,
  concept_id: CONCEPT,
  name: "Transformers",
  created_at: "2026-12-05T10:00:00Z",
  map_ready: true,
  counts: { learned: 1, fading: 0, learning: 1, unknown: 2, total: 4 },
};

function learnStep(over: Partial<NextStep> = {}): NextStep {
  return {
    kind: "learn",
    action: "start",
    topic_id: TOPIC,
    concept_id: CONCEPT,
    concept_name: "Attention",
    state: null,
    count: 0,
    ...over,
  };
}

describe("NextSteps", () => {
  test("with nothing to study it says so, and names the day of the next review", () => {
    render(
      <NextSteps steps={[]} topics={[]} nextReviewAt="2026-12-14T10:00:00Z" />,
    );
    expect(screen.getByText(/Nothing to study right now\./)).toBeVisible();
    expect(screen.getByText(/Next review \w+\./)).toBeVisible();
  });

  test("with nothing to study and no review booked, it does not name a day", () => {
    render(<NextSteps steps={[]} topics={[]} nextReviewAt={null} />);
    expect(screen.getByText("Nothing to study right now.")).toBeVisible();
    expect(screen.queryByText(/Next review/)).not.toBeInTheDocument();
  });

  test("a learning card without a state shows no state chip, and its topic's name", () => {
    render(<NextSteps steps={[learnStep()]} topics={[TOPIC_ROW]} nextReviewAt={null} />);
    expect(screen.getByText("Attention")).toBeVisible();
    expect(screen.getByText("Transformers")).toBeVisible();
    expect(screen.getByRole("link", { name: "Start" })).toHaveAttribute(
      "href",
      `/topics/${TOPIC}?concept=${CONCEPT}`,
    );
  });

  test("a card whose topic is not in the list shows no topic name", () => {
    render(<NextSteps steps={[learnStep()]} topics={[]} nextReviewAt={null} />);
    expect(screen.getByText("Attention")).toBeVisible();
    expect(screen.queryByText("Transformers")).not.toBeInTheDocument();
  });

  test("a card with no topic has no action link", () => {
    render(
      <NextSteps
        steps={[learnStep({ topic_id: null, concept_id: null })]}
        topics={[TOPIC_ROW]}
        nextReviewAt={null}
      />,
    );
    expect(screen.getByText("Attention")).toBeVisible();
    expect(screen.queryByRole("link")).not.toBeInTheDocument();
  });
});

describe("PendingGrades", () => {
  test("with no answers waiting it draws nothing", () => {
    render(<PendingGrades grades={[]} />);
    expect(screen.queryByRole("heading", { name: "Waiting for grades" })).not.toBeInTheDocument();
  });

  test("an answer whose concept has no topic is shown without an Open link", () => {
    const grade: PendingGrade = {
      id: GRADE,
      concept_id: CONCEPT,
      concept_name: "Attention",
      topic_id: null,
      created_at: "2026-12-10T10:00:00Z",
    };
    render(<PendingGrades grades={[grade]} />);
    expect(screen.getByText("Attention")).toBeVisible();
    expect(screen.getByText("Grade pending")).toBeVisible();
    expect(screen.queryByRole("link", { name: "Open" })).not.toBeInTheDocument();
  });
});

describe("TopicProgress", () => {
  test("with no topics it draws nothing", () => {
    render(<TopicProgress topics={[]} />);
    expect(screen.queryByRole("heading", { name: "Your topics" })).not.toBeInTheDocument();
  });

  test("a topic whose map is still being built says so instead of a bar", () => {
    render(<TopicProgress topics={[{ ...TOPIC_ROW, map_ready: false }]} />);
    expect(screen.getByText("The map is still being built.")).toBeVisible();
    expect(screen.queryByRole("img")).not.toBeInTheDocument();
  });
});

describe("weekday", () => {
  test("gives the name of the day a review falls due", () => {
    expect(weekday("2026-12-14T10:00:00Z")).toMatch(/^[A-Za-z]+$/);
  });
});
