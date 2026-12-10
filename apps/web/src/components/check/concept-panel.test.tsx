import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, test, vi } from "vitest";

import type { Result, VerificationOut } from "@/lib/api";

const fake = vi.hoisted(() => ({
  knowThis: vi.fn(),
  dontKnowThis: vi.fn(),
  verification: vi.fn(),
  dropVerification: vi.fn(),
  answerQuestion: vi.fn(),
}));
vi.mock("@/lib/api", async (original) => ({
  ...(await original<typeof import("@/lib/api")>()),
  api: () => fake,
}));

import { ConceptPanel, PREPARE_POLL_MS } from "./concept-panel";

const q = (id: string, answered = false): VerificationOut["questions"][number] => ({
  id,
  level: "recall",
  kind: "mcq",
  stem: `Question ${id}?`,
  options: ["a", "b"],
  answered,
});
const view = (over: Partial<VerificationOut>): Result<VerificationOut> => ({
  ok: true,
  data: { id: "v1", concept_id: "c1", status: "verifying", chip: "Verifying", questions: [q("q1"), q("q2")], ...over },
});

function setup() {
  const onChip = vi.fn();
  const onChanged = vi.fn();
  const onClose = vi.fn();
  render(
    <ConceptPanel
      concept={{ ref: "loops", name: "Loops", conceptId: "c1", state: "unknown" }}
      onChip={onChip}
      onChanged={onChanged}
      onClose={onClose}
    />,
  );
  return { onChip, onChanged, onClose };
}

beforeEach(() => {
  vi.clearAllMocks();
  fake.dropVerification.mockResolvedValue({ ok: true, data: {} });
});

describe("ConceptPanel", () => {
  test("I know this starts a verification and shows the first question", async () => {
    const user = userEvent.setup();
    fake.knowThis.mockResolvedValue(view({}));
    const { onChip, onChanged } = setup();
    await user.click(screen.getByRole("button", { name: /I know this/ }));
    expect(await screen.findByText("Question q1?")).toBeInTheDocument();
    expect(screen.getByText("Quick proof: 2 questions")).toBeInTheDocument();
    expect(onChip).toHaveBeenLastCalledWith("loops", "Verifying");
    expect(onChanged).not.toHaveBeenCalled(); // the state does not change until graded
  });

  test("K starts it from the keyboard", async () => {
    const user = userEvent.setup();
    fake.knowThis.mockResolvedValue(view({}));
    setup();
    await user.keyboard("k");
    expect(await screen.findByText("Question q1?")).toBeInTheDocument();
    expect(fake.knowThis).toHaveBeenCalledWith("c1");
  });

  test("I don't know this asks the API and reloads the map", async () => {
    const user = userEvent.setup();
    fake.dontKnowThis.mockResolvedValue({ ok: true, data: { concept_id: "c1", state: "unknown" } });
    const { onChanged } = setup();
    await user.click(screen.getByRole("button", { name: /I don't know this/ }));
    await waitFor(() => expect(onChanged).toHaveBeenCalledTimes(1));
    expect(fake.dontKnowThis).toHaveBeenCalledWith("c1");
  });

  test("Preparing questions polls until the API has the questions", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
      fake.knowThis.mockResolvedValue(view({ status: "preparing", chip: "Preparing questions", questions: [] }));
      fake.verification.mockResolvedValue(view({}));
      const { onChip } = setup();
      await user.click(screen.getByRole("button", { name: /I know this/ }));
      expect(await screen.findByTestId("concept-chip")).toHaveTextContent("Preparing questions");
      await act(async () => {
        await vi.advanceTimersByTimeAsync(PREPARE_POLL_MS + 10);
      });
      expect(await screen.findByText("Question q1?")).toBeInTheDocument();
      expect(onChip).toHaveBeenLastCalledWith("loops", "Verifying");
    } finally {
      vi.useRealTimers();
    }
  });

  test("Skip check drops the verification and reloads nothing", async () => {
    const user = userEvent.setup();
    fake.knowThis.mockResolvedValue(view({}));
    const { onChip, onChanged } = setup();
    await user.click(screen.getByRole("button", { name: /I know this/ }));
    await user.click(await screen.findByRole("button", { name: "Skip check" }));
    expect(fake.dropVerification).toHaveBeenCalledWith("v1");
    expect(onChip).toHaveBeenLastCalledWith("loops", null);
    expect(onChanged).not.toHaveBeenCalled();
    expect(screen.getByText("Check skipped. Nothing changed.")).toBeInTheDocument();
  });

  test("answering both questions finishes the check and reloads the map", async () => {
    const user = userEvent.setup();
    fake.knowThis.mockResolvedValue(view({}));
    fake.answerQuestion.mockResolvedValue({ ok: true, data: { answer_id: "a", status: "graded", passed: true } });
    fake.verification
      .mockResolvedValueOnce(view({ questions: [q("q1", true), q("q2")] }))
      .mockResolvedValueOnce(view({ status: "done", chip: null, questions: [q("q1", true), q("q2", true)] }));
    const { onChanged } = setup();
    await user.click(screen.getByRole("button", { name: /I know this/ }));
    await screen.findByText("Question q1?");
    await user.keyboard("1s{Enter}");
    await user.keyboard("{Enter}");
    await screen.findByText("Question q2?");
    await user.keyboard("2g{Enter}");
    await screen.findByText("Correct.");
    await user.keyboard("{Enter}");
    await waitFor(() => expect(onChanged).toHaveBeenCalledTimes(1));
    expect(screen.getByText("Check finished. Your map is up to date.")).toBeInTheDocument();
    // The learner was sure of the first answer and guessing on the second: the tag goes with each.
    expect(fake.answerQuestion).toHaveBeenNthCalledWith(1, "q1", { index: 0, text: "" }, undefined, "sure");
    expect(fake.answerQuestion).toHaveBeenNthCalledWith(2, "q2", { index: 1, text: "" }, undefined, "unsure");
  });

  test("a failed Skip check says so and keeps the check open", async () => {
    const user = userEvent.setup();
    fake.knowThis.mockResolvedValue(view({}));
    fake.dropVerification.mockResolvedValue({ ok: false, code: "network_error", retryAfter: null, status: 0 });
    const { onChip } = setup();
    await user.click(screen.getByRole("button", { name: /I know this/ }));
    await user.click(await screen.findByRole("button", { name: "Skip check" }));
    expect(await screen.findByRole("alert")).toBeInTheDocument();
    expect(screen.queryByText("Check skipped. Nothing changed.")).not.toBeInTheDocument();
    expect(onChip).not.toHaveBeenLastCalledWith("loops", null);
    expect(screen.getByText("Question q1?")).toBeInTheDocument();
  });

  test("Skip check stays visible while the start request runs", async () => {
    const user = userEvent.setup();
    let finish: (value: Result<VerificationOut>) => void = () => {};
    fake.knowThis.mockReturnValue(new Promise((resolve) => (finish = resolve)));
    setup();
    await user.click(screen.getByRole("button", { name: /I know this/ }));
    await user.click(await screen.findByRole("button", { name: "Skip check" }));
    expect(screen.getByText("Check skipped. Nothing changed.")).toBeInTheDocument();
    await act(async () => finish(view({})));
    expect(fake.dropVerification).toHaveBeenCalledWith("v1"); // dropped when it answers
    expect(screen.queryByText("Question q1?")).not.toBeInTheDocument();
  });

  test("Skip check stays visible while answers wait to be graded", async () => {
    const user = userEvent.setup();
    fake.knowThis.mockResolvedValue(view({ questions: [q("q1")] }));
    fake.answerQuestion.mockResolvedValue({ ok: true, data: { answer_id: "a", status: "pending", passed: null } });
    fake.verification.mockResolvedValue(view({ questions: [q("q1")] }));
    setup();
    await user.click(screen.getByRole("button", { name: /I know this/ }));
    await screen.findByText("Question q1?");
    await user.keyboard("1s{Enter}");
    await screen.findByText(/Grade pending/);
    await user.keyboard("{Enter}");
    expect(await screen.findByText(/waiting to be graded/)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Skip check" }));
    expect(fake.dropVerification).toHaveBeenCalledWith("v1");
  });

  test("leaving the panel mid-check drops the verification and clears the chip", async () => {
    const user = userEvent.setup();
    fake.knowThis.mockResolvedValue(view({}));
    const onChip = vi.fn();
    const { unmount } = render(
      <ConceptPanel
        concept={{ ref: "loops", name: "Loops", conceptId: "c1", state: "unknown" }}
        onChip={onChip}
        onChanged={vi.fn()}
        onClose={vi.fn()}
      />,
    );
    await user.click(screen.getByRole("button", { name: /I know this/ }));
    await screen.findByText("Question q1?");
    unmount();
    expect(onChip).toHaveBeenLastCalledWith("loops", null);
    expect(fake.dropVerification).toHaveBeenCalledWith("v1");
  });

  test("a failed call shows a message and leaves the panel usable", async () => {
    const user = userEvent.setup();
    fake.knowThis.mockResolvedValue({ ok: false, code: "network_error", retryAfter: null, status: 0 });
    setup();
    await user.click(screen.getByRole("button", { name: /I know this/ }));
    expect(await screen.findByRole("alert")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /I know this/ })).toBeEnabled();
  });
});
