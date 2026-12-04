import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, test, vi } from "vitest";

import type { ProbeOut } from "@/lib/api";

const fake = vi.hoisted(() => ({
  answerQuestion: vi.fn(),
  probe: vi.fn(),
  dropProbe: vi.fn(),
}));
vi.mock("@/lib/api", async (original) => ({
  ...(await original<typeof import("@/lib/api")>()),
  api: () => fake,
}));

import { ProbePanel } from "./probe-panel";

type Item = ProbeOut["items"][number];
const item = (concept: string, over: Partial<Item> = {}): Item => ({
  concept_id: concept,
  outcome: "pending",
  question: { id: `q-${concept}`, level: "apply", kind: "mcq", stem: `Question ${concept}?`, options: ["one", "two"] },
  inferred_concept_ids: [],
  opened_concept_ids: [],
  ...over,
});
const view = (items: Item[], status: ProbeOut["status"] = "active"): ProbeOut => ({
  id: "p1",
  topic_id: "t1",
  status,
  items,
});

function setup(initial: ProbeOut) {
  const onSettled = vi.fn();
  const onFinished = vi.fn();
  render(<ProbePanel initial={initial} onSettled={onSettled} onFinished={onFinished} />);
  return { onSettled, onFinished };
}

async function answerFirstOption(user: ReturnType<typeof userEvent.setup>) {
  await user.click(screen.getByRole("radio", { name: /one/ }));
  await user.click(screen.getByRole("button", { name: /Sure/ }));
  await user.click(screen.getByTestId("check-submit"));
}

beforeEach(() => {
  vi.clearAllMocks();
  fake.dropProbe.mockResolvedValue({ ok: true, data: {} });
});

describe("ProbePanel", () => {
  test("asks the first question in the check card and sends the answer with the probe id", async () => {
    const user = userEvent.setup();
    fake.answerQuestion.mockResolvedValue({ ok: true, data: { answer_id: "a1", status: "graded", passed: true } });
    fake.probe.mockResolvedValue({ ok: true, data: view([item("a", { outcome: "passed", question: null }), item("b")]) });
    setup(view([item("a"), item("b")]));
    expect(screen.getByText("Question a?")).toBeInTheDocument();
    await answerFirstOption(user);
    await waitFor(() => expect(fake.answerQuestion).toHaveBeenCalledWith("q-a", { index: 0, text: "" }, "p1"));
  });

  test("a pass tells the page what the API proved, right away", async () => {
    const user = userEvent.setup();
    fake.answerQuestion.mockResolvedValue({ ok: true, data: { answer_id: "a1", status: "graded", passed: true } });
    fake.probe.mockResolvedValue({
      ok: true,
      data: view([item("a", { outcome: "passed", question: null, inferred_concept_ids: ["x"] }), item("b", { outcome: "skipped", question: null })], "done"),
    });
    const { onSettled } = setup(view([item("a"), item("b")]));
    await answerFirstOption(user);
    await waitFor(() => expect(onSettled).toHaveBeenCalledWith({ proved: ["a", "x"], opened: [] }));
    expect(await screen.findByText("Correct.")).toBeInTheDocument();
  });

  test("a fail tells the page which concepts opened, and the next question comes after Next", async () => {
    const user = userEvent.setup();
    fake.answerQuestion.mockResolvedValue({ ok: true, data: { answer_id: "a1", status: "graded", passed: false } });
    fake.probe.mockResolvedValue({
      ok: true,
      data: view([item("a", { outcome: "failed", question: null, opened_concept_ids: ["x", "y"] }), item("b")]),
    });
    const { onSettled, onFinished } = setup(view([item("a"), item("b")]));
    await answerFirstOption(user);
    await waitFor(() => expect(onSettled).toHaveBeenCalledWith({ proved: [], opened: ["x", "y"] }));
    expect(await screen.findByText("Not quite.")).toBeInTheDocument();
    expect(screen.getByText("Question a?")).toBeInTheDocument(); // the result stays until Next
    await user.click(screen.getByTestId("check-next"));
    expect(await screen.findByText("Question b?")).toBeInTheDocument();
    expect(onFinished).not.toHaveBeenCalled();
  });

  test("finishes after the last question", async () => {
    const user = userEvent.setup();
    fake.answerQuestion.mockResolvedValue({ ok: true, data: { answer_id: "a1", status: "graded", passed: false } });
    fake.probe.mockResolvedValue({
      ok: true,
      data: view([item("a", { outcome: "failed", question: null })], "done"),
    });
    const { onFinished } = setup(view([item("a")]));
    await answerFirstOption(user);
    await user.click(await screen.findByTestId("check-next"));
    expect(onFinished).toHaveBeenCalledTimes(1);
  });

  test("Skip check drops the probe and closes the panel", async () => {
    const user = userEvent.setup();
    const { onFinished } = setup(view([item("a"), item("b")]));
    await user.click(screen.getAllByRole("button", { name: "Skip check" })[0]!);
    expect(fake.dropProbe).toHaveBeenCalledWith("p1");
    await waitFor(() => expect(onFinished).toHaveBeenCalledTimes(1));
  });
});
