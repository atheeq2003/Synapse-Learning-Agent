import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, test, vi } from "vitest";

import type { Dashboard, Result } from "@/lib/api";

const fake = vi.hoisted(() => ({
  dashboard: vi.fn(),
  streak: vi.fn(),
  currentPlan: vi.fn(),
  // The ask box stays hidden here: its allowance never answers in these tests.
  agentAllowance: vi.fn(() => new Promise(() => {})),
}));
vi.mock("@/lib/api", async (original) => ({
  ...(await original<typeof import("@/lib/api")>()),
  api: () => fake,
}));

const nav = vi.hoisted(() => ({ push: vi.fn() }));
vi.mock("next/navigation", () => ({ useRouter: () => ({ push: nav.push }) }));

// The graph needs a real canvas; the screen's own rules are under test here.
vi.mock("@/components/dashboard/graph-panel", () => ({
  GraphPanel: () => "graph panel",
}));

const seeded = vi.hoisted(() => ({ openNewTopicWith: vi.fn(), openNewTopic: vi.fn() }));
vi.mock("@/components/new-topic-provider", () => ({ useNewTopic: () => seeded }));

import { DashboardScreen } from "./dashboard-screen";

const TOPIC = "11111111-1111-4111-8111-111111111111";
const CONCEPT = "33333333-3333-4333-8333-333333333333";
const GRADE = "44444444-4444-4444-8444-444444444444";

const EMPTY: Dashboard = {
  due_reviews: 0,
  next_review_at: null,
  next_steps: [],
  topics: [],
  graph: [],
  pending_grades: [],
  guided: [],
};

const LOADED: Dashboard = {
  due_reviews: 2,
  next_review_at: null,
  next_steps: [
    {
      kind: "review",
      action: "review",
      topic_id: null,
      concept_id: null,
      concept_name: null,
      state: null,
      count: 2,
    },
    {
      kind: "learn",
      action: "continue",
      topic_id: TOPIC,
      concept_id: CONCEPT,
      concept_name: "Attention",
      state: "learning",
      count: 0,
    },
  ],
  topics: [
    {
      topic_id: TOPIC,
      concept_id: CONCEPT,
      name: "Transformers",
      created_at: "2026-12-05T10:00:00Z",
      map_ready: true,
      counts: { learned: 1, fading: 0, learning: 1, unknown: 2, total: 4 },
    },
  ],
  graph: [],
  pending_grades: [
    {
      id: GRADE,
      concept_id: CONCEPT,
      concept_name: "Attention",
      topic_id: TOPIC,
      created_at: "2026-12-10T10:00:00Z",
    },
  ],
  guided: [],
};

function answer(data: Dashboard): Result<Dashboard> {
  return { ok: true, data };
}

beforeEach(() => {
  fake.dashboard.mockReset();
  fake.streak.mockReset();
  fake.streak.mockResolvedValue({ ok: true, data: { days: 0 } });
  fake.currentPlan.mockResolvedValue({ ok: true, data: null });
  nav.push.mockReset();
  seeded.openNewTopicWith.mockReset();
});

describe("DashboardScreen", () => {
  test("a first visit asks what to learn, with three examples and no graph", async () => {
    fake.dashboard.mockResolvedValue(answer(EMPTY));
    render(<DashboardScreen />);

    expect(await screen.findByRole("heading", { name: "What do you want to learn?" })).toBeVisible();
    expect(screen.getByRole("button", { name: "Transformers" })).toBeVisible();
    expect(screen.getByRole("button", { name: "Linear algebra" })).toBeVisible();
    expect(screen.getByRole("button", { name: "Rust ownership" })).toBeVisible();
    expect(screen.queryByText("graph panel")).not.toBeInTheDocument();
  });

  test("an example starts the New topic flow on that topic", async () => {
    fake.dashboard.mockResolvedValue(answer(EMPTY));
    render(<DashboardScreen />);
    await userEvent.click(await screen.findByRole("button", { name: "Linear algebra" }));
    expect(seeded.openNewTopicWith).toHaveBeenCalledWith("Linear algebra");
  });

  test("a typed topic starts the New topic flow on what was typed", async () => {
    fake.dashboard.mockResolvedValue(answer(EMPTY));
    render(<DashboardScreen />);
    const input = await screen.findByLabelText("Topic");
    await userEvent.type(input, "  Hidden Markov models  ");
    await userEvent.click(screen.getByRole("button", { name: "Start" }));
    expect(seeded.openNewTopicWith).toHaveBeenCalledWith("Hidden Markov models");
  });

  test("the cards, the pending grade and the topic progress are shown as the API sent them", async () => {
    fake.dashboard.mockResolvedValue(answer(LOADED));
    render(<DashboardScreen />);

    const review = await screen.findByRole("link", { name: "Review 2" });
    expect(review).toHaveAttribute("href", "/review");
    expect(screen.getByRole("link", { name: "Continue" })).toHaveAttribute(
      "href",
      `/topics/${TOPIC}?concept=${CONCEPT}`,
    );
    expect(screen.getByRole("link", { name: /Transformers/ })).toHaveAttribute(
      "href",
      `/topics/${TOPIC}`,
    );
    expect(screen.getByText("Grade pending")).toBeVisible();
    expect(screen.getByRole("img", { name: "Learned 1, Fading 0, Learning 1, Unknown 2" })).toBeVisible();
    expect(screen.getByRole("button", { name: "Open graph" })).toHaveAttribute(
      "aria-expanded",
      "false",
    );
  });

  test("a whitespace-only topic starts nothing", async () => {
    fake.dashboard.mockResolvedValue(answer(EMPTY));
    render(<DashboardScreen />);
    const input = await screen.findByLabelText("Topic");
    await userEvent.type(input, "   ");
    fireEvent.submit(input.closest("form") as HTMLFormElement);
    expect(seeded.openNewTopicWith).not.toHaveBeenCalled();
  });

  test("on a small screen Open graph shows the graph", async () => {
    fake.dashboard.mockResolvedValue(answer(LOADED));
    render(<DashboardScreen />);
    const open = await screen.findByRole("button", { name: "Open graph" });
    await userEvent.click(open);
    expect(open).toHaveAttribute("aria-expanded", "true");
    expect(document.getElementById("dashboard-graph")).toHaveClass("block");
  });

  test("a failed load says so and Try again loads the page", async () => {
    fake.dashboard.mockResolvedValueOnce({ ok: false, code: "server", retryAfter: null, status: 500 });
    fake.dashboard.mockResolvedValueOnce(answer(EMPTY));
    render(<DashboardScreen />);

    expect(await screen.findByRole("alert")).toBeVisible();
    await userEvent.click(screen.getByRole("button", { name: "Try again" }));
    await waitFor(() =>
      expect(screen.getByRole("heading", { name: "What do you want to learn?" })).toBeVisible(),
    );
  });
});
