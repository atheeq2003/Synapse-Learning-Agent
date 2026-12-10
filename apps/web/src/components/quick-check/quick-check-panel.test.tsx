import { act, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, test, vi } from "vitest";

import type { QuickCheckOut, Result } from "@/lib/api";
import { QUICK_POLL_MS } from "@/lib/quick-check/quick-check";

const fake = vi.hoisted(() => ({
  answerQuickCheck: vi.fn(),
  dropQuickCheck: vi.fn(),
  quickCheck: vi.fn(),
}));
vi.mock("@/lib/api", async (original) => ({
  ...(await original<typeof import("@/lib/api")>()),
  api: () => fake,
}));

import { QuickCheckPanel } from "./quick-check-panel";

const question = (id: string, level: QuickCheckOut["questions"][number]["level"], passed: boolean | null = null) => ({
  id,
  level,
  kind: "mcq" as const,
  stem: `Stem ${id}?`,
  options: ["Yes", "No"],
  passed,
});

function check(over: Partial<QuickCheckOut>): QuickCheckOut {
  return {
    id: "qc1",
    concept_id: "c1",
    status: "active",
    questions: [question("q1", "recall"), question("q2", "apply"), question("q3", "transfer"), question("q4", "recall")],
    position: 1,
    total: 4,
    start_state: "learning",
    state: "learning",
    changed: false,
    score: 0.5,
    ...over,
  };
}

const ok = <T,>(data: T): Result<T> => ({ ok: true, data }) as Result<T>;

function setup(initial: QuickCheckOut, extra: { onEnd?: () => void; onView?: () => void } = {}) {
  const onEnd = vi.fn(extra.onEnd);
  const onView = vi.fn(extra.onView);
  const onAgain = vi.fn();
  const onOpenScore = vi.fn();
  render(
    <QuickCheckPanel
      conceptName="Gradient descent"
      check={initial}
      onView={onView}
      onEnd={onEnd}
      onAgain={onAgain}
      onOpenScore={onOpenScore}
    />,
  );
  return { onEnd, onView, onAgain, onOpenScore };
}

beforeEach(() => {
  vi.clearAllMocks();
  fake.dropQuickCheck.mockResolvedValue(ok(check({ status: "dropped" })));
});

afterEach(() => {
  vi.useRealTimers();
});

describe("QuickCheckPanel", () => {
  test("shows the first question with its level and the progress 1 of 4", () => {
    setup(check({}));
    expect(screen.getByTestId("quick-check-progress")).toHaveTextContent("1 of 4");
    expect(screen.getByText("Stem q1?")).toBeInTheDocument();
    expect(screen.getByText(/Recall/)).toBeInTheDocument();
  });

  test("an answer shows its result at once and Next moves to the second question", async () => {
    const user = userEvent.setup();
    const afterFirst = check({
      position: 2,
      questions: [question("q1", "recall", true), question("q2", "apply"), question("q3", "transfer"), question("q4", "recall")],
    });
    fake.answerQuickCheck.mockResolvedValue(ok({ passed: true, check: afterFirst }));
    setup(check({}));
    await user.click(screen.getByRole("radio", { name: /Yes/ }));
    await user.click(screen.getByRole("button", { name: /Guessing/ }));
    await user.click(screen.getByRole("button", { name: "Submit" }));
    expect(fake.answerQuickCheck).toHaveBeenCalledWith("qc1", "q1", 0, "unsure");
    expect(await screen.findByText(/Correct/)).toBeInTheDocument();
    await user.click(screen.getByTestId("check-next"));
    expect(screen.getByText("Stem q2?")).toBeInTheDocument();
    expect(screen.getByTestId("quick-check-progress")).toHaveTextContent("2 of 4");
  });

  test("a finished check lists each result, the state, and one announcement when the state moved", async () => {
    const user = userEvent.setup();
    const done = check({
      status: "done",
      questions: [
        question("q1", "recall", true),
        question("q2", "apply", false),
        question("q3", "transfer", true),
        question("q4", "recall", true),
      ],
      position: 4,
      state: "learned",
      changed: true,
      score: 0.84,
    });
    const last = check({
      position: 4,
      questions: [question("q1", "recall", true), question("q2", "apply", false), question("q3", "transfer", true), question("q4", "recall")],
    });
    fake.answerQuickCheck.mockResolvedValue(ok({ passed: true, check: done }));
    const { onEnd, onOpenScore } = setup(last);
    await user.click(screen.getByRole("radio", { name: /Yes/ }));
    await user.click(screen.getByRole("button", { name: /Guessing/ }));
    await user.click(screen.getByRole("button", { name: "Submit" }));
    await user.click(await screen.findByTestId("check-next"));

    const results = screen.getByTestId("quick-check-results");
    const rows = within(results).getAllByRole("listitem");
    expect(rows).toHaveLength(4);
    expect(rows[1]).toHaveTextContent("Incorrect");
    expect(rows[0]).toHaveTextContent("Correct");
    expect(screen.getByTestId("quick-check-state")).toHaveTextContent("Learned");
    expect(screen.getByTestId("state-announcement")).toHaveTextContent(
      "Gradient descent is now Learned, mastery 0.84",
    );
    await user.click(screen.getByRole("button", { name: "Why this score?" }));
    expect(onOpenScore).toHaveBeenCalledTimes(1);
    expect(onEnd).toHaveBeenCalledWith(expect.objectContaining({ status: "done", changed: true }));
  });

  test("no announcement when the state did not change", async () => {
    const user = userEvent.setup();
    const done = check({ status: "done", questions: [question("q1", "recall", true)], position: 1, total: 1, changed: false });
    fake.answerQuickCheck.mockResolvedValue(ok({ passed: true, check: done }));
    setup(check({ questions: [question("q1", "recall")], position: 1, total: 1 }));
    await user.click(screen.getByRole("radio", { name: /Yes/ }));
    await user.click(screen.getByRole("button", { name: /Guessing/ }));
    await user.click(screen.getByRole("button", { name: "Submit" }));
    await user.click(await screen.findByTestId("check-next"));
    expect(screen.queryByTestId("state-announcement")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Check me again" })).toBeInTheDocument();
  });

  test("skipping keeps the answers given, marks the rest not answered and changes nothing else", async () => {
    const user = userEvent.setup();
    const skipped = check({
      status: "dropped",
      questions: [question("q1", "recall", true), question("q2", "apply"), question("q3", "transfer"), question("q4", "recall")],
    });
    fake.dropQuickCheck.mockResolvedValue(ok(skipped));
    const { onEnd } = setup(check({}));
    await user.click(screen.getAllByRole("button", { name: "Skip check" })[0]!);
    expect(fake.dropQuickCheck).toHaveBeenCalledWith("qc1");
    expect(await screen.findByText(/Check skipped/)).toBeInTheDocument();
    const rows = within(screen.getByTestId("quick-check-results")).getAllByRole("listitem");
    expect(rows[1]).toHaveTextContent("Not answered");
    expect(onEnd).toHaveBeenCalledWith(expect.objectContaining({ status: "dropped" }));
    expect(screen.queryByTestId("state-announcement")).not.toBeInTheDocument();
  });

  test("the skip button on the question card ends the check the same way", async () => {
    const user = userEvent.setup();
    const { onEnd } = setup(check({}));
    await user.click(screen.getAllByRole("button", { name: "Skip check" })[1]!);
    expect(fake.dropQuickCheck).toHaveBeenCalledWith("qc1");
    expect(await screen.findByText(/Check skipped/)).toBeInTheDocument();
    expect(onEnd).toHaveBeenCalledTimes(1);
  });

  test("without a score explainer, a finished check offers no 'Why this score?' link", async () => {
    const user = userEvent.setup();
    const done = check({ status: "done", questions: [question("q1", "recall", true)], position: 1, total: 1 });
    fake.answerQuickCheck.mockResolvedValue(ok({ passed: true, check: done }));
    render(
      <QuickCheckPanel
        conceptName="Gradient descent"
        check={check({ questions: [question("q1", "recall")], position: 1, total: 1 })}
        onView={vi.fn()}
        onEnd={vi.fn()}
        onAgain={vi.fn()}
      />,
    );
    await user.click(screen.getByRole("radio", { name: /Yes/ }));
    await user.click(screen.getByRole("button", { name: /Guessing/ }));
    await user.click(screen.getByRole("button", { name: "Submit" }));
    await user.click(await screen.findByTestId("check-next"));
    expect(screen.getByTestId("quick-check-state")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Why this score?" })).not.toBeInTheDocument();
  });

  test("a failed answer shows the error on the card and the question stays open", async () => {
    const user = userEvent.setup();
    fake.answerQuickCheck.mockResolvedValue({ ok: false, code: "server_error", retryAfter: null, status: 500 });
    setup(check({}));
    await user.click(screen.getByRole("radio", { name: /Yes/ }));
    await user.click(screen.getByRole("button", { name: /Guessing/ }));
    await user.click(screen.getByRole("button", { name: "Submit" }));
    expect(await screen.findByText("Something went wrong. Try again.")).toBeInTheDocument();
    expect(screen.getByText("Stem q1?")).toBeInTheDocument();
    expect(screen.queryByTestId("check-next")).not.toBeInTheDocument();
  });

  test("a failed skip shows the error and keeps the check open", async () => {
    const user = userEvent.setup();
    fake.dropQuickCheck.mockResolvedValue({ ok: false, code: "server_error", retryAfter: null, status: 500 });
    const { onEnd } = setup(check({}));
    await user.click(screen.getAllByRole("button", { name: "Skip check" })[0]!);
    expect(await screen.findByRole("alert")).toHaveTextContent("Something went wrong. Try again.");
    expect(screen.getByText("Stem q1?")).toBeInTheDocument();
    expect(onEnd).not.toHaveBeenCalled();
  });

  test("while preparing, a poll that succeeds shows the first question", async () => {
    vi.useFakeTimers();
    fake.quickCheck.mockResolvedValue(ok(check({ status: "active" })));
    setup(check({ status: "preparing", questions: [], position: 0, total: 0 }));
    expect(screen.getByRole("status")).toHaveTextContent("Preparing questions");
    await act(async () => {
      vi.advanceTimersByTime(QUICK_POLL_MS);
    });
    expect(fake.quickCheck).toHaveBeenCalledWith("qc1");
    expect(screen.getByText("Stem q1?")).toBeInTheDocument();
    expect(screen.queryByText("Preparing questions…")).not.toBeInTheDocument();
  });

  test("while preparing, a poll that fails keeps waiting", async () => {
    vi.useFakeTimers();
    fake.quickCheck.mockResolvedValue({ ok: false, code: "server_error", retryAfter: null, status: 500 });
    setup(check({ status: "preparing", questions: [], position: 0, total: 0 }));
    await act(async () => {
      vi.advanceTimersByTime(QUICK_POLL_MS);
    });
    expect(fake.quickCheck).toHaveBeenCalledTimes(1);
    expect(screen.getByRole("status")).toHaveTextContent("Preparing questions");
    expect(screen.queryByText("Stem q1?")).not.toBeInTheDocument();
  });
});
