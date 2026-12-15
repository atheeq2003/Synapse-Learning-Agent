import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, test, vi } from "vitest";

const fake = vi.hoisted(() => ({ rateMessage: vi.fn() }));
vi.mock("@/lib/api", async (original) => ({
  ...(await original<typeof import("@/lib/api")>()),
  api: () => fake,
}));

import { Message } from "@/components/tutor/message";
import { RatingControls } from "@/components/tutor/rating-controls";

const ok = (rating: string, blockId: string | null = null) => ({ ok: true, data: { rating, block_id: blockId } });
const analogy = (id: string, text: string) => `\`\`\`analogy:${id}\n${text}\n\`\`\``;
const reply = (content: string, status: "complete" | "streaming" | "failed" = "complete") => ({
  id: "m1",
  role: "assistant" as const,
  content,
  status,
  errorCode: null,
  relate: null,
  question: null,
});
const show = (message = reply("Loops repeat.")) =>
  render(<Message message={message} first={false} canRetry={false} onRetry={() => undefined} />);

beforeEach(() => vi.clearAllMocks());

describe("RatingControls", () => {
  test("two named buttons, none pressed, in a labelled group", () => {
    render(<RatingControls messageId="m1" scope="message" />);
    const group = screen.getByRole("group", { name: "Rate this explanation" });
    expect(group).toBeInTheDocument();
    for (const name of ["Helpful", "Not helpful"]) {
      expect(screen.getByRole("button", { name })).toHaveAttribute("aria-pressed", "false");
    }
  });

  test("a rating sends the message, value and a key, then says thanks and shows pressed", async () => {
    fake.rateMessage.mockResolvedValue(ok("helpful"));
    render(<RatingControls messageId="m1" scope="message" />);
    await userEvent.click(screen.getByRole("button", { name: "Helpful" }));
    expect(fake.rateMessage).toHaveBeenCalledWith("m1", {
      rating: "helpful",
      blockId: null,
      idempotencyKey: expect.stringMatching(/.{8,}/),
    });
    expect(await screen.findByText("Thanks, noted")).toBeInTheDocument();
    expect(screen.getByRole("status")).toHaveTextContent("Thanks, noted");
    expect(screen.getByRole("button", { name: "Helpful" })).toHaveAttribute("aria-pressed", "true");
  });

  test("choosing the other option sends a new rating with a new key", async () => {
    fake.rateMessage.mockResolvedValueOnce(ok("helpful")).mockResolvedValueOnce(ok("not_helpful"));
    render(<RatingControls messageId="m1" scope="message" />);
    await userEvent.click(screen.getByRole("button", { name: "Helpful" }));
    await userEvent.click(screen.getByRole("button", { name: "Not helpful" }));
    await waitFor(() => expect(fake.rateMessage).toHaveBeenCalledTimes(2));
    const keys = fake.rateMessage.mock.calls.map(([, body]) => body.idempotencyKey);
    expect(keys[0]).not.toBe(keys[1]);
    expect(screen.getByRole("button", { name: "Not helpful" })).toHaveAttribute("aria-pressed", "true");
    expect(screen.getByRole("button", { name: "Helpful" })).toHaveAttribute("aria-pressed", "false");
  });

  test("choosing the same option again sends nothing", async () => {
    fake.rateMessage.mockResolvedValue(ok("helpful"));
    render(<RatingControls messageId="m1" scope="message" />);
    await userEvent.click(screen.getByRole("button", { name: "Helpful" }));
    await userEvent.click(screen.getByRole("button", { name: "Helpful" }));
    expect(fake.rateMessage).toHaveBeenCalledTimes(1);
  });

  test("a failure shows an alert, keeps the old choice and lets the learner try again", async () => {
    fake.rateMessage.mockResolvedValue({ ok: false, code: "network_error", retryAfter: null, status: 0 });
    render(<RatingControls messageId="m1" scope="message" />);
    await userEvent.click(screen.getByRole("button", { name: "Helpful" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Can't reach Synapse");
    expect(screen.getByRole("button", { name: "Helpful" })).toHaveAttribute("aria-pressed", "false");
    expect(screen.queryByText("Thanks, noted")).not.toBeInTheDocument();
    fake.rateMessage.mockResolvedValue(ok("helpful"));
    await userEvent.click(screen.getByRole("button", { name: "Helpful" }));
    expect(await screen.findByText("Thanks, noted")).toBeInTheDocument();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  test("a retry after a failure reuses the key, a new choice gets a new one", async () => {
    fake.rateMessage
      .mockResolvedValueOnce({ ok: false, code: "network_error", retryAfter: null, status: 0 })
      .mockResolvedValueOnce(ok("helpful"))
      .mockResolvedValueOnce(ok("not_helpful"));
    render(<RatingControls messageId="m1" scope="message" />);
    await userEvent.click(screen.getByRole("button", { name: "Helpful" }));
    await screen.findByRole("alert");
    await userEvent.click(screen.getByRole("button", { name: "Helpful" }));
    await screen.findByText("Thanks, noted");
    await userEvent.click(screen.getByRole("button", { name: "Not helpful" }));
    await waitFor(() => expect(fake.rateMessage).toHaveBeenCalledTimes(3));
    const keys = fake.rateMessage.mock.calls.map(([, body]) => body.idempotencyKey);
    expect(keys[0]).toBe(keys[1]);
    expect(keys[2]).not.toBe(keys[1]);
  });

  test("the controls are reachable by keyboard", async () => {
    fake.rateMessage.mockResolvedValue(ok("not_helpful"));
    render(<RatingControls messageId="m1" scope="message" />);
    await userEvent.tab();
    expect(screen.getByRole("button", { name: "Helpful" })).toHaveFocus();
    await userEvent.tab();
    await userEvent.keyboard("{Enter}");
    expect(fake.rateMessage).toHaveBeenCalledWith("m1", expect.objectContaining({ rating: "not_helpful" }));
  });

  test("the controls reveal on hover, focus and touch by class, and stay once used", async () => {
    fake.rateMessage.mockResolvedValue(ok("helpful"));
    render(<RatingControls messageId="m1" scope="message" />);
    const box = screen.getByTestId("rating-message");
    expect(box).toHaveAttribute("data-shown", "false");
    for (const name of ["group-hover/message:opacity-100", "group-focus-within/message:opacity-100", "pointer-coarse:opacity-100"]) {
      expect(box.className).toContain(name);
    }
    await userEvent.click(screen.getByRole("button", { name: "Helpful" }));
    expect(box).toHaveAttribute("data-shown", "true");
  });
});

describe("Message ratings and analogy blocks", () => {
  test("a finished tutor message has controls for the explanation", () => {
    show();
    expect(screen.getByRole("group", { name: "Rate this explanation" })).toBeInTheDocument();
  });

  test("a streaming, failed or pending message has none", () => {
    for (const message of [reply("so far", "streaming"), reply("so far", "failed"), { ...reply("hi"), id: "pending-1" }]) {
      const { unmount } = show(message);
      expect(screen.queryByRole("group")).not.toBeInTheDocument();
      unmount();
    }
  });

  test("an analogy block is drawn as a figure with its own controls and its own id in the request", async () => {
    fake.rateMessage.mockResolvedValue(ok("not_helpful", "record-player"));
    show(reply(`Loops repeat.\n\n${analogy("record-player", "A loop is a record player.")}\n\nTry it.`));
    const block = screen.getByTestId("analogy-block");
    expect(block).toHaveAttribute("data-analogy", "record-player");
    expect(block).toHaveTextContent("A loop is a record player.");
    expect(block).not.toHaveTextContent("analogy:");
    const group = screen.getByRole("group", { name: "Rate this analogy" });
    await userEvent.click(within(group).getByRole("button", { name: "Not helpful" }));
    expect(fake.rateMessage).toHaveBeenCalledWith(
      "m1",
      expect.objectContaining({ rating: "not_helpful", blockId: "record-player" }),
    );
  });

  test("two blocks with one id get one set of controls; two ids get two", () => {
    show(reply([analogy("a1", "One."), analogy("a1", "Again."), analogy("b2", "Two.")].join("\n\n")));
    expect(screen.getAllByTestId("analogy-block")).toHaveLength(3);
    expect(screen.getAllByRole("group", { name: "Rate this analogy" })).toHaveLength(2);
  });

  test("a marker that is not well formed is an ordinary code block, with no controls", () => {
    show(reply("```analogy:Bad Id\ntext\n```\n\n```analogy\nplain\n```"));
    expect(screen.queryByTestId("analogy-block")).not.toBeInTheDocument();
    expect(screen.queryByRole("group", { name: "Rate this analogy" })).not.toBeInTheDocument();
  });

  test("a failed or pending message draws its analogy without controls", () => {
    const content = analogy("a1", "One.");
    for (const message of [reply(content, "failed"), { ...reply(content), id: "pending-1" }]) {
      const { unmount } = show(message);
      expect(screen.getByTestId("analogy-block")).toBeInTheDocument();
      expect(screen.queryByRole("group")).not.toBeInTheDocument();
      unmount();
    }
  });

  test("only the blocks the API knows get controls: the first twelve, none over 3000 characters", () => {
    const many = Array.from({ length: 13 }, (_, n) => analogy(`b${n}`, `Block ${n}.`)).join("\n\n");
    const { unmount } = show(reply(many));
    expect(screen.getAllByTestId("analogy-block")).toHaveLength(13);
    expect(screen.getAllByRole("group", { name: "Rate this analogy" })).toHaveLength(12);
    unmount();
    show(reply(analogy("long", "x".repeat(3001))));
    expect(screen.getByTestId("analogy-block")).toBeInTheDocument();
    expect(screen.queryByRole("group", { name: "Rate this analogy" })).not.toBeInTheDocument();
  });

  test("a block still streaming is drawn without controls", () => {
    show(reply(analogy("a1", "Half a thought"), "streaming"));
    expect(screen.getByTestId("analogy-block")).toBeInTheDocument();
    expect(screen.queryByRole("group")).not.toBeInTheDocument();
  });
});
