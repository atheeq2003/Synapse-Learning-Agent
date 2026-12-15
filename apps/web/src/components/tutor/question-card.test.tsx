import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, test, vi } from "vitest";

import { QuestionCard } from "@/components/tutor/question-card";
import type { TutorQuestion } from "@/lib/tutor/thread";

const fake = vi.hoisted(() => ({ answerQuestion: vi.fn() }));
vi.mock("@/lib/api", async (original) => ({
  ...(await original<typeof import("@/lib/api")>()),
  api: () => fake,
}));

const QUESTION: TutorQuestion = {
  id: "q1",
  level: "recall",
  stem: "Which is a limit?",
  options: ["A value it never reaches", "A value it settles toward"],
};

beforeEach(() => vi.clearAllMocks());

describe("QuestionCard", () => {
  test("shows the stem and options as one radio group, and no key", () => {
    render(<QuestionCard question={QUESTION} />);
    const group = screen.getByRole("group", { name: "Which is a limit?" });
    expect(within(group).getAllByRole("radio")).toHaveLength(2);
    expect(screen.getByRole("button", { name: "Check answer" })).toBeDisabled();
    expect(screen.queryByText(/answer key|correct answer/i)).toBeNull();
  });

  test("checking a picked option sends its index and says correct when graded right", async () => {
    fake.answerQuestion.mockResolvedValue({
      ok: true,
      data: { answer_id: "a1", status: "graded", passed: true, rubric_version: null },
    });
    render(<QuestionCard question={QUESTION} />);
    await userEvent.click(screen.getByRole("radio", { name: "A value it settles toward" }));
    await userEvent.click(screen.getByRole("button", { name: "Check answer" }));
    await waitFor(() => expect(screen.getByText("Correct.")).toBeInTheDocument());
    expect(fake.answerQuestion).toHaveBeenCalledWith("q1", { index: 1, text: "" });
    expect(screen.getByRole("radio", { name: "A value it settles toward" })).toBeDisabled();
  });

  test("the result takes focus, since the check button goes away once it is used", async () => {
    fake.answerQuestion.mockResolvedValue({
      ok: true,
      data: { answer_id: "a6", status: "graded", passed: true, rubric_version: null },
    });
    render(<QuestionCard question={QUESTION} />);
    await userEvent.click(screen.getByRole("radio", { name: "A value it settles toward" }));
    await userEvent.click(screen.getByRole("button", { name: "Check answer" }));
    await waitFor(() => expect(screen.getByRole("status")).toHaveFocus());
  });

  test("a wrong answer is recorded and says so, without showing the key", async () => {
    fake.answerQuestion.mockResolvedValue({
      ok: true,
      data: { answer_id: "a2", status: "graded", passed: false, rubric_version: null },
    });
    render(<QuestionCard question={QUESTION} />);
    await userEvent.click(screen.getByRole("radio", { name: "A value it never reaches" }));
    await userEvent.click(screen.getByRole("button", { name: "Check answer" }));
    expect(await screen.findByText("Not quite. Your answer is recorded.")).toBeInTheDocument();
  });

  test("a pending grade says it is pending, not right or wrong", async () => {
    fake.answerQuestion.mockResolvedValue({
      ok: true,
      data: { answer_id: "a3", status: "pending", passed: null, rubric_version: null },
    });
    render(<QuestionCard question={QUESTION} />);
    await userEvent.click(screen.getByRole("radio", { name: "A value it never reaches" }));
    await userEvent.click(screen.getByRole("button", { name: "Check answer" }));
    expect(await screen.findByText(/Grading is pending/)).toBeInTheDocument();
    expect(screen.queryByText("Correct.")).toBeNull();
  });

  test("a failed save says so and the learner can check again", async () => {
    fake.answerQuestion.mockResolvedValueOnce({ ok: false, error: { code: "server" } });
    fake.answerQuestion.mockResolvedValueOnce({
      ok: true,
      data: { answer_id: "a4", status: "graded", passed: true, rubric_version: null },
    });
    render(<QuestionCard question={QUESTION} />);
    await userEvent.click(screen.getByRole("radio", { name: "A value it settles toward" }));
    await userEvent.click(screen.getByRole("button", { name: "Check answer" }));
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("could not be saved");
    expect(alert).toHaveFocus();
    await userEvent.click(screen.getByRole("button", { name: "Check answer" }));
    expect(await screen.findByText("Correct.")).toBeInTheDocument();
  });
});
