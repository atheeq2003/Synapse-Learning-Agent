import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, test, vi } from "vitest";

import type { ReviewAnswer, ReviewItem, ReviewSession, Result } from "@/lib/api";

vi.mock("next/navigation", () => ({
  useRouter: () => ({ replace: vi.fn() }),
  usePathname: () => "/review",
}));

const fake = vi.hoisted(() => ({
  reviewSession: vi.fn(),
  reviewSummary: vi.fn(),
  answerReview: vi.fn(),
}));
vi.mock("@/lib/api", async (original) => ({
  ...(await original<typeof import("@/lib/api")>()),
  api: () => fake,
}));

import { ReviewSessionView } from "./review-screen";

const CONCEPT = "c1";
const item = (over: Partial<ReviewItem> = {}): ReviewItem => ({
  concept_id: CONCEPT,
  concept_name: "Vanishing gradients",
  topic_name: "Deep learning",
  last_reviewed_days_ago: 12,
  start_state: "fading",
  question: {
    id: "q1",
    level: "apply",
    kind: "mcq",
    stem: "Which one shrinks?",
    options: ["Loss", "Gradient", "Batch"],
  },
  ...over,
});
const session = (over: Partial<ReviewSession> = {}): Result<ReviewSession> => ({
  ok: true,
  data: {
    due_total: 1,
    items: [item()],
    left_out: 0,
    cap: 20,
    grading_available: true,
    grading_resets_on: null,
    next_due_at: null,
    ...over,
  },
});
const graded = (passed: boolean, state: ReviewAnswer["state"]): Result<ReviewAnswer> => ({
  ok: true,
  data: { answer_id: "a1", status: "graded", passed, state },
});

beforeEach(() => {
  vi.resetAllMocks();
  fake.reviewSummary.mockResolvedValue({
    ok: true,
    data: { due: 0, next_due_at: "2026-12-15T10:00:00Z" },
  });
});

describe("the review session", () => {
  test("says how many are due and that the session covers the most overdue", async () => {
    fake.reviewSession.mockResolvedValue(
      session({ due_total: 47, items: [item()], cap: 20 }),
    );
    render(<ReviewSessionView />);
    expect(
      await screen.findByText("47 due. This session covers the 20 most overdue."),
    ).toBeInTheDocument();
  });

  test("each review card shows the concept, the topic, how long ago and the position", async () => {
    fake.reviewSession.mockResolvedValue(
      session({ items: Array.from({ length: 12 }, (_, i) => item({ concept_id: `c${i}` })) }),
    );
    render(<ReviewSessionView />);
    const card = await screen.findByRole("group", { name: "Review of Vanishing gradients" });
    expect(card).toHaveTextContent("Vanishing gradients");
    expect(card).toHaveTextContent("Deep learning · Last reviewed 12 days ago");
    expect(card).toHaveTextContent("1 of 12");
  });

  test("with no model only multiple-choice questions are served, with the day the budget resets", async () => {
    fake.reviewSession.mockResolvedValue(
      session({ grading_available: false, grading_resets_on: "2027-01-01" }),
    );
    render(<ReviewSessionView />);
    expect(
      await screen.findByText(/Written answers come back when your budget resets on .*2027/),
    ).toBeInTheDocument();
    expect(screen.getAllByRole("radio")).toHaveLength(3);
    expect(screen.queryByRole("textbox", { name: "Your answer" })).toBeNull();
  });

  test("reviews that cannot be served yet are counted as ready later", async () => {
    fake.reviewSession.mockResolvedValue(session({ due_total: 2, items: [], left_out: 2 }));
    render(<ReviewSessionView />);
    expect(await screen.findByText("2 reviews will be ready later.")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Back to dashboard" })).toHaveAttribute("href", "/");
  });

  test("when nothing is due it says when the next review is", async () => {
    fake.reviewSession.mockResolvedValue(
      session({ due_total: 0, items: [], next_due_at: "2026-12-15T10:00:00Z" }),
    );
    render(<ReviewSessionView />);
    expect(await screen.findByTestId("review-empty")).toHaveTextContent(
      /^Nothing due\. Next review \w+\.$/,
    );
  });

  test("Enter goes to the next review, and the summary lists the state changes and the next due day", async () => {
    const user = userEvent.setup();
    fake.reviewSession.mockResolvedValue(
      session({
        due_total: 2,
        items: [
          item(),
          item({
            concept_id: "c2",
            concept_name: "Backpropagation",
            topic_name: null,
            last_reviewed_days_ago: 1,
            start_state: "learned",
            question: { id: "q2", level: "recall", kind: "mcq", stem: "What runs back?", options: ["a", "b"] },
          }),
        ],
      }),
    );
    fake.answerReview
      .mockResolvedValueOnce(graded(true, "learned"))
      .mockResolvedValueOnce(graded(false, "learned"));
    render(<ReviewSessionView />);

    await screen.findByRole("group", { name: "Review of Vanishing gradients" });
    await user.keyboard("1s{Enter}");
    await waitFor(() => expect(screen.getByTestId("check-result")).toHaveTextContent("Correct."));
    expect(fake.answerReview).toHaveBeenLastCalledWith(CONCEPT, "q1", { index: 0, text: "" }, "sure");
    await user.keyboard("{Enter}");

    await screen.findByRole("group", { name: "Review of Backpropagation" });
    await user.keyboard("2g{Enter}");
    await waitFor(() => expect(screen.getByTestId("check-result")).toHaveTextContent("Not quite."));
    await user.keyboard("{Enter}");

    expect(await screen.findByTestId("review-count")).toHaveTextContent("2 reviewed");
    expect(screen.getByRole("list", { name: "State changes" })).toHaveTextContent(
      "Vanishing gradients: Fading → Learned",
    );
    expect(await screen.findByText(/^Next review \w+\.$/)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Back to dashboard" })).toBeInTheDocument();
  });
});
