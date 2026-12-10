import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, test, vi } from "vitest";

import { StateChip } from "@/components/states/state-chip";
import type { ScoreEvent, ScoreExplanation } from "@/lib/api";

const fake = vi.hoisted(() => ({ conceptScore: vi.fn() }));
vi.mock("@/lib/api", async (original) => ({
  ...(await original<typeof import("@/lib/api")>()),
  api: () => fake,
}));

import { CLEAR_FLAG_TEXT, ScoreExplainer, ScoreTable } from "./score-explainer";

const events: ScoreEvent[] = [
  {
    occurred_at: "2026-12-09T12:00:00Z",
    signal: "downstream_mistake",
    passed: false,
    effect: -0.08,
    raised: false,
    source: null,
  },
  {
    occurred_at: "2026-12-08T12:00:00Z",
    signal: "chat_signal",
    passed: true,
    effect: 0.12,
    raised: true,
    source: { kind: "message", topic_id: "t1", message_id: "m1" },
  },
  {
    occurred_at: "2026-12-07T12:00:00Z",
    signal: "check_answer",
    passed: true,
    effect: 0.64,
    raised: true,
    source: { kind: "check", question: "What does a for loop do?", answered_correctly: true },
  },
];

const explanation = (over: Partial<ScoreExplanation> = {}): ScoreExplanation => ({
  concept_id: "c1",
  state: "learning",
  score: 0.68,
  config_version: "1+fsrs-6.3",
  misconception: false,
  events,
  ...over,
});

describe("ScoreTable", () => {
  test("lists the events in the order sent, each effect with its sign and colour", () => {
    render(<ScoreTable conceptId="c1" events={events} />);
    const rows = screen.getAllByTestId("score-event");
    expect(rows.map((row) => within(row).getByTestId("score-effect").textContent)).toEqual([
      "−0.08",
      "+0.12",
      "+0.64",
    ]);
    const effects = screen.getAllByTestId("score-effect");
    expect(effects[0]).toHaveClass("text-misconception");
    expect(effects[1]).toHaveClass("text-state-learned-text");
    expect(rows[0]).toHaveTextContent("Dec 9, 2026");
    expect(rows[0]).toHaveTextContent("Mistake on a concept that builds on it");
    expect(rows[0]).toHaveTextContent("No source");
    expect(rows[1]).toHaveTextContent("Chat signal (weak)");
  });

  test("a move too small to show still has its sign", () => {
    render(<ScoreTable conceptId="c1" events={[{ ...events[0]!, effect: 0 }]} />);
    expect(screen.getByTestId("score-effect")).toHaveTextContent("−0.00");
  });

  test("a message source links into the thread", () => {
    render(<ScoreTable conceptId="c1" events={events} />);
    expect(screen.getByRole("link", { name: "Message" })).toHaveAttribute(
      "href",
      "/topics/t1?concept=c1&message=m1",
    );
  });

  test("where the thread is on screen, the link asks for the message instead of navigating", async () => {
    const open = vi.fn();
    render(<ScoreTable conceptId="c1" events={events} onOpenMessage={open} />);
    await userEvent.click(screen.getByRole("link", { name: "Message" }));
    expect(open).toHaveBeenCalledWith("m1");
  });

  test("a check source opens to show the question", async () => {
    render(<ScoreTable conceptId="c1" events={events} />);
    const check = screen.getByRole("button", { name: "Check" });
    expect(check).toHaveAttribute("aria-expanded", "false");
    await userEvent.click(check);
    expect(screen.getByTestId("score-check")).toHaveTextContent(
      "What does a for loop do?You answered correctly.",
    );
  });
});

describe("ScoreExplainer", () => {
  beforeEach(() => {
    fake.conceptScore.mockReset();
  });

  test("shows the score at 24px mono, the events and the config version", async () => {
    fake.conceptScore.mockResolvedValue({ ok: true, data: explanation() });
    render(<ScoreExplainer conceptId="c1" name="Loops" onClose={() => undefined} />);
    const value = await screen.findByTestId("score-value");
    expect(value).toHaveTextContent("0.68");
    expect(value).toHaveClass("font-mono", "text-2xl");
    expect(screen.getAllByTestId("score-event")).toHaveLength(3);
    expect(screen.getByTestId("score-config")).toHaveTextContent("Config version 1+fsrs-6.3");
    expect(screen.queryByTestId("score-flag")).toBeNull();
    expect(fake.conceptScore).toHaveBeenCalledWith("c1");
  });

  test("an open flag says how to clear it", async () => {
    fake.conceptScore.mockResolvedValue({ ok: true, data: explanation({ misconception: true }) });
    render(<ScoreExplainer conceptId="c1" name="Loops" onClose={() => undefined} />);
    expect(await screen.findByTestId("score-flag")).toHaveTextContent(CLEAR_FLAG_TEXT);
  });

  test("Escape closes it, and a failed load says so", async () => {
    fake.conceptScore.mockResolvedValue({ ok: false, code: "network_error", retryAfter: null, status: 0 });
    const close = vi.fn();
    render(<ScoreExplainer conceptId="c1" name="Loops" onClose={close} />);
    expect(await screen.findByRole("alert")).toBeInTheDocument();
    await userEvent.keyboard("{Escape}");
    expect(close).toHaveBeenCalledOnce();
  });
});

describe("StateChip with a score", () => {
  test("shows the number and opens the explainer on Enter", async () => {
    const open = vi.fn();
    render(<StateChip state="learned" score={0.84} onOpenScore={open} />);
    const chip = screen.getByRole("button", { name: /Learned 0\.84/ });
    chip.focus();
    await userEvent.keyboard("{Enter}");
    expect(open).toHaveBeenCalledOnce();
  });

  test("an Unknown chip with an open flag explains but shows no number", () => {
    render(<StateChip state="unknown" score={0} misconception onOpenScore={() => undefined} />);
    expect(screen.getByRole("button")).toHaveTextContent("Unknown, why this score?");
  });

  test("without a score it is not a button", () => {
    render(<StateChip state="unknown" onOpenScore={() => undefined} />);
    expect(screen.queryByRole("button")).toBeNull();
  });
});
