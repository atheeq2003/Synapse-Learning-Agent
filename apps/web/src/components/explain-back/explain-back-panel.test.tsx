import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, test, vi } from "vitest";

import type { ExplainBackOut, Result } from "@/lib/api";

const fake = vi.hoisted(() => ({ explainBack: vi.fn() }));
vi.mock("@/lib/api", async (original) => ({
  ...(await original<typeof import("@/lib/api")>()),
  api: () => fake,
}));

import { ExplainBackPanel } from "./explain-back-panel";

const GOOD = "The outer derivative times the inner derivative, with the inner taken at x.";

function feedback(over: Partial<ExplainBackOut> = {}): ExplainBackOut {
  return {
    id: "eb1",
    concept_id: "c1",
    points: [
      { key_point_id: "kp_outer", text: "Outer derivative times inner.", result: "covered", misconception_id: null },
      { key_point_id: "kp_inner", text: "Inner derivative taken at x.", result: "missed", misconception_id: null },
      { key_point_id: "kp_sign", text: "No sign change.", result: "misconception", misconception_id: "sign_flip" },
    ],
    start_state: "learning",
    state: "learning",
    changed: false,
    ...over,
  };
}

function renderPanel(overrides: Partial<React.ComponentProps<typeof ExplainBackPanel>> = {}) {
  const props = {
    conceptId: "c1",
    conceptName: "Chain rule",
    onClose: vi.fn(),
    onRecorded: vi.fn(),
    onAskTutor: vi.fn(),
    ...overrides,
  };
  render(<ExplainBackPanel {...props} />);
  return props;
}

beforeEach(() => {
  fake.explainBack.mockReset();
});

describe("explain it back: the answer", () => {
  test("shows the prompt with the concept and a word count", async () => {
    renderPanel();
    expect(screen.getByLabelText("Explain Chain rule in your own words, as if to a colleague.")).toBeInTheDocument();
    expect(screen.getByTestId("explain-back-count")).toHaveTextContent("0 words");
    await userEvent.type(screen.getByRole("textbox"), "entropy measures");
    expect(screen.getByTestId("explain-back-count")).toHaveTextContent("2 words");
  });

  test("an empty answer is refused with a hint and sends nothing", async () => {
    renderPanel();
    await userEvent.click(screen.getByRole("button", { name: "Check my explanation" }));
    expect(screen.getByRole("alert")).toHaveTextContent("Write a sentence or two");
    expect(fake.explainBack).not.toHaveBeenCalled();
  });

  test("a one-word answer is refused with a hint and sends nothing", async () => {
    renderPanel();
    await userEvent.type(screen.getByRole("textbox"), "entropy");
    await userEvent.click(screen.getByRole("button", { name: "Check my explanation" }));
    expect(screen.getByRole("alert")).toHaveTextContent("Add a few more words");
    expect(fake.explainBack).not.toHaveBeenCalled();
  });

  test("a valid answer is sent to the concept with the learner's text", async () => {
    fake.explainBack.mockResolvedValue({ ok: true, data: feedback() } satisfies Result<ExplainBackOut>);
    renderPanel();
    await userEvent.type(screen.getByRole("textbox"), GOOD);
    await userEvent.click(screen.getByRole("button", { name: "Check my explanation" }));
    expect(fake.explainBack).toHaveBeenCalledWith("c1", GOOD, expect.any(String));
  });

  test("a retry of the same text reuses the key; an edited text sends a new one", async () => {
    fake.explainBack
      .mockResolvedValueOnce({ ok: false, code: "grader_unavailable", retryAfter: null, status: 503 })
      .mockResolvedValueOnce({ ok: true, data: feedback() })
      .mockResolvedValueOnce({ ok: true, data: feedback() });
    renderPanel();
    const box = screen.getByRole("textbox");
    await userEvent.type(box, GOOD);
    await userEvent.click(screen.getByRole("button", { name: "Check my explanation" }));
    await userEvent.click(screen.getByRole("button", { name: "Check my explanation" }));
    const keys = fake.explainBack.mock.calls.map((call) => call[2]);
    expect(keys[1]).toBe(keys[0]);
    await userEvent.click(screen.getByRole("button", { name: "Try again" }));
    await userEvent.type(screen.getByRole("textbox"), GOOD);
    await userEvent.click(screen.getByRole("button", { name: "Check my explanation" }));
    expect(keys[2]).not.toBe(keys[0]);
  });

  test("the checklist takes focus when it replaces the answer box", async () => {
    fake.explainBack.mockResolvedValue({ ok: true, data: feedback() });
    renderPanel();
    await userEvent.type(screen.getByRole("textbox"), GOOD);
    await userEvent.click(screen.getByRole("button", { name: "Check my explanation" }));
    expect(screen.getByRole("heading", { name: "Explain it back" })).toHaveFocus();
  });

  test("a failed check shows the reason and keeps the text", async () => {
    fake.explainBack.mockResolvedValue({
      ok: false,
      code: "grader_unavailable",
      retryAfter: null,
      status: 503,
    });
    renderPanel();
    await userEvent.type(screen.getByRole("textbox"), GOOD);
    await userEvent.click(screen.getByRole("button", { name: "Check my explanation" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Nothing was recorded");
    expect(screen.getByRole("textbox")).toHaveValue(GOOD);
  });
});

describe("explain it back: the checklist", () => {
  beforeEach(() => {
    fake.explainBack.mockResolvedValue({ ok: true, data: feedback() });
  });

  async function submitGood() {
    await userEvent.type(screen.getByRole("textbox"), GOOD);
    await userEvent.click(screen.getByRole("button", { name: "Check my explanation" }));
    return screen.findByRole("list", { name: "Key points" });
  }

  test("each key point shows covered, missed or misconception and no score", async () => {
    renderPanel();
    const list = await submitGood();
    const items = within(list).getAllByRole("listitem");
    expect(items).toHaveLength(3);
    expect(items.map((item) => item.getAttribute("data-result"))).toEqual(["covered", "missed", "misconception"]);
    expect(within(list).getByText("Misconception", { selector: "span" })).toBeInTheDocument();
    expect(screen.queryByText(/score|mastery|%/i)).not.toBeInTheDocument();
  });

  test("only missed points offer 'Ask the tutor about this'", async () => {
    const props = renderPanel();
    const list = await submitGood();
    const asks = within(list).getAllByRole("button", { name: "Ask the tutor about this" });
    expect(asks).toHaveLength(1);
    const [ask] = asks;
    if (ask === undefined) throw new Error("no ask button");
    await userEvent.click(ask);
    expect(props.onAskTutor).toHaveBeenCalledWith(
      'I missed this point about Chain rule: "Inner derivative taken at x.". Can you explain it?',
    );
  });

  test("the map is loaded again only when the state moved, after the learner is done", async () => {
    fake.explainBack.mockResolvedValue({ ok: true, data: feedback({ changed: true, state: "learned" }) });
    const props = renderPanel();
    await submitGood();
    expect(props.onRecorded).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole("button", { name: "Done" }));
    expect(props.onRecorded).toHaveBeenCalledTimes(1);
    expect(props.onClose).toHaveBeenCalledTimes(1);
  });

  test("an unchanged state does not reload the map", async () => {
    const props = renderPanel();
    await submitGood();
    await userEvent.click(screen.getByRole("button", { name: "Done" }));
    expect(props.onRecorded).not.toHaveBeenCalled();
    expect(props.onClose).toHaveBeenCalledTimes(1);
  });
});
