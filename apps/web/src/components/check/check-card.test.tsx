import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, test, vi } from "vitest";

import { CheckCard, type CheckOutcome, type CheckQuestion } from "./check-card";

const mcq: CheckQuestion = {
  id: "q1",
  level: "apply",
  kind: "mcq",
  stem: "Which is right?",
  options: ["One", "Two", "Three"],
};
const free: CheckQuestion = { id: "q2", level: "transfer", kind: "free_text", stem: "Explain it.", options: [] };

function setup(question: CheckQuestion, outcome: CheckOutcome | Promise<CheckOutcome> = { status: "graded", passed: true }) {
  const onSubmit = vi.fn(() => Promise.resolve(outcome));
  const onNext = vi.fn();
  const onSkip = vi.fn();
  render(<CheckCard question={question} position={{ index: 1, total: 2 }} onSubmit={onSubmit} onNext={onNext} onSkip={onSkip} />);
  return { onSubmit, onNext, onSkip };
}

describe("CheckCard", () => {
  test("shows the level tag, one question and an unset confidence", () => {
    setup(mcq);
    expect(screen.getByTestId("level-tag")).toHaveTextContent("Apply");
    expect(screen.getByText("Which is right?")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Sure/ })).toHaveAttribute("aria-pressed", "false");
    expect(screen.getByRole("button", { name: /Guessing/ })).toHaveAttribute("aria-pressed", "false");
    expect(screen.getByRole("button", { name: "Submit" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Skip check" })).toBeEnabled();
  });

  test("an answer alone is not enough: confidence must be set before Submit", async () => {
    const user = userEvent.setup();
    setup(mcq);
    await user.keyboard("2");
    expect(screen.getByRole("radio", { name: /Two/ })).toHaveAttribute("aria-checked", "true");
    expect(screen.getByRole("button", { name: "Submit" })).toBeDisabled();
    await user.keyboard("g");
    expect(screen.getByRole("button", { name: /Guessing/ })).toHaveAttribute("aria-pressed", "true");
    expect(screen.getByRole("button", { name: "Submit" })).toBeEnabled();
    await user.keyboard("S");
    expect(screen.getByRole("button", { name: /Sure/ })).toHaveAttribute("aria-pressed", "true");
  });

  test("keys 1-4 ignore options that do not exist", async () => {
    const user = userEvent.setup();
    setup(mcq);
    await user.keyboard("4");
    expect(screen.getAllByRole("radio").every((r) => r.getAttribute("aria-checked") === "false")).toBe(true);
  });

  test("Enter submits, an MCQ result shows at once, and Enter goes next", async () => {
    const user = userEvent.setup();
    const { onSubmit, onNext } = setup(mcq);
    await user.keyboard("1s{Enter}");
    await waitFor(() => expect(screen.getByTestId("check-result")).toHaveTextContent("Correct."));
    expect(onSubmit).toHaveBeenCalledWith({ index: 0, text: "" }, "sure");
    expect(screen.getByTestId("check-card")).toHaveAttribute("data-result", "correct");
    await user.keyboard("{Enter}");
    expect(onNext).toHaveBeenCalledTimes(1);
  });

  test("a wrong answer is marked wrong", async () => {
    const user = userEvent.setup();
    setup(mcq, { status: "graded", passed: false });
    await user.keyboard("3g{Enter}");
    await waitFor(() => expect(screen.getByTestId("check-card")).toHaveAttribute("data-result", "wrong"));
    expect(screen.getByTestId("check-result")).toHaveTextContent("Not quite.");
  });

  test("a free-text answer shows Grading… and then the result", async () => {
    const user = userEvent.setup();
    let finish: (value: CheckOutcome) => void = () => {};
    setup(free, new Promise<CheckOutcome>((resolve) => (finish = resolve)));
    await user.type(screen.getByLabelText("Your answer"), "the outer times the inner");
    await user.click(screen.getByRole("button", { name: /Sure/ }));
    await user.click(screen.getByRole("button", { name: "Submit" }));
    expect(screen.getByTestId("check-result")).toHaveTextContent("Grading…");
    finish({ status: "graded", passed: true });
    await waitFor(() => expect(screen.getByTestId("check-result")).toHaveTextContent("Correct."));
  });

  test("typing S or 1 in the textarea types, it does not set confidence", async () => {
    const user = userEvent.setup();
    setup(free);
    await user.type(screen.getByLabelText("Your answer"), "s1g");
    expect(screen.getByLabelText("Your answer")).toHaveValue("s1g");
    expect(screen.getByRole("button", { name: /Sure/ })).toHaveAttribute("aria-pressed", "false");
  });

  test("a pending grade shows Grade pending with a dotted border", async () => {
    const user = userEvent.setup();
    setup(free, { status: "pending" });
    await user.type(screen.getByLabelText("Your answer"), "words");
    await user.click(screen.getByRole("button", { name: /Guessing/ }));
    await user.click(screen.getByRole("button", { name: "Submit" }));
    await waitFor(() => expect(screen.getByTestId("check-result")).toHaveTextContent("Grade pending"));
    expect(screen.getByLabelText("Your answer").className).toContain("border-dotted");
  });

  test("Skip check is always there and only calls onSkip", async () => {
    const user = userEvent.setup();
    const { onSkip, onSubmit } = setup(mcq);
    await user.click(screen.getByRole("button", { name: "Skip check" }));
    expect(onSkip).toHaveBeenCalledTimes(1);
    expect(onSubmit).not.toHaveBeenCalled();
  });

  test("a network error lets the learner try again", async () => {
    const user = userEvent.setup();
    const { onSubmit } = setup(mcq, { status: "error" });
    await user.keyboard("1s{Enter}");
    await waitFor(() => expect(screen.getByTestId("check-result")).toHaveTextContent("did not go through"));
    expect(screen.getByRole("button", { name: "Submit" })).toBeEnabled();
    await user.keyboard("{Enter}");
    await waitFor(() => expect(onSubmit).toHaveBeenCalledTimes(2));
  });
});
