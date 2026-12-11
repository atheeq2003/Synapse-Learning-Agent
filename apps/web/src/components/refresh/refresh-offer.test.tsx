import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, test, vi } from "vitest";

import type { RefreshOffer, RefreshReview, Result } from "@/lib/api";

const fake = vi.hoisted(() => ({
  refreshOffer: vi.fn(),
  refreshReview: vi.fn(),
  answerReview: vi.fn(),
}));
vi.mock("@/lib/api", async (original) => ({
  ...(await original<typeof import("@/lib/api")>()),
  api: () => fake,
}));

import { RefreshOffer as Offer } from "./refresh-offer";

const PREREQUISITE = "22222222-2222-4222-8222-222222222222";
const offer = (over: Partial<NonNullable<RefreshOffer["offer"]>> = {}): Result<RefreshOffer> => ({
  ok: true,
  data: {
    offer: { concept_id: PREREQUISITE, name: "Vanishing gradients", state: "fading", ...over },
  },
});
const none: Result<RefreshOffer> = { ok: true, data: { offer: null } };
const review = (item: RefreshReview["item"]): Result<RefreshReview> => ({
  ok: true,
  data: { item, grading_available: true, grading_resets_on: null },
});
const item = {
  concept_id: PREREQUISITE,
  concept_name: "Vanishing gradients",
  topic_name: null,
  last_reviewed_days_ago: 30,
  start_state: "fading" as const,
  question: {
    id: "q-1",
    level: "recall" as const,
    kind: "mcq" as const,
    stem: "What is the gradient?",
    options: ["a", "b"],
  },
};

beforeEach(() => {
  fake.refreshOffer.mockReset();
  fake.refreshReview.mockReset();
  fake.answerReview.mockReset();
});

describe("RefreshOffer", () => {
  test("offers the weak prerequisite with the words and both actions", async () => {
    fake.refreshOffer.mockResolvedValue(offer());
    render(<Offer conceptId="c-1" />);
    expect(
      await screen.findByText("Vanishing gradients is Fading. Refresh it first? About 2 minutes."),
    ).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Refresh first" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Skip" })).toBeInTheDocument();
    expect(fake.refreshOffer).toHaveBeenCalledWith("c-1");
  });

  test("skip hands focus back to the panel", async () => {
    fake.refreshOffer.mockResolvedValue(offer());
    const onLeave = vi.fn();
    render(<Offer conceptId="c-1" onLeave={onLeave} />);
    await userEvent.click(await screen.findByRole("button", { name: "Skip" }));
    expect(onLeave).toHaveBeenCalledTimes(1);
  });

  test("shows nothing when there is no offer", async () => {
    fake.refreshOffer.mockResolvedValue(none);
    render(<Offer conceptId="c-1" />);
    await waitFor(() => expect(fake.refreshOffer).toHaveBeenCalled());
    expect(screen.queryByTestId("refresh-offer")).not.toBeInTheDocument();
  });

  test("shows nothing when the offer cannot be read", async () => {
    fake.refreshOffer.mockResolvedValue({ ok: false, status: 500, error: { code: "x", title: "x" } });
    render(<Offer conceptId="c-1" />);
    await waitFor(() => expect(fake.refreshOffer).toHaveBeenCalled());
    expect(screen.queryByTestId("refresh-offer")).not.toBeInTheDocument();
  });

  test("skip removes the offer and answers nothing", async () => {
    fake.refreshOffer.mockResolvedValue(offer());
    render(<Offer conceptId="c-1" />);
    await userEvent.click(await screen.findByRole("button", { name: "Skip" }));
    expect(screen.queryByTestId("refresh-offer")).not.toBeInTheDocument();
    expect(fake.refreshReview).not.toHaveBeenCalled();
    expect(fake.answerReview).not.toHaveBeenCalled();
  });

  test("refresh first shows the one review of that prerequisite", async () => {
    fake.refreshOffer.mockResolvedValue(offer());
    fake.refreshReview.mockResolvedValue(review(item));
    render(<Offer conceptId="c-1" />);
    await userEvent.click(await screen.findByRole("button", { name: "Refresh first" }));
    expect(fake.refreshReview).toHaveBeenCalledWith(PREREQUISITE);
    expect(await screen.findByText("What is the gradient?")).toBeInTheDocument();
  });

  test("a refresh with no review to serve leaves no card", async () => {
    fake.refreshOffer.mockResolvedValue(offer());
    fake.refreshReview.mockResolvedValue(review(null));
    render(<Offer conceptId="c-1" />);
    await userEvent.click(await screen.findByRole("button", { name: "Refresh first" }));
    await waitFor(() => expect(screen.queryByTestId("refresh-offer")).not.toBeInTheDocument());
    expect(screen.queryByTestId("refresh-review")).not.toBeInTheDocument();
  });

  test("skipping the review ends the refresh and records nothing", async () => {
    fake.refreshOffer.mockResolvedValue(offer());
    fake.refreshReview.mockResolvedValue(review(item));
    render(<Offer conceptId="c-1" />);
    await userEvent.click(await screen.findByRole("button", { name: "Refresh first" }));
    await userEvent.click(await screen.findByRole("button", { name: /skip check/i }));
    expect(screen.queryByTestId("refresh-review")).not.toBeInTheDocument();
    expect(fake.answerReview).not.toHaveBeenCalled();
  });

  test("the map is loaded again once the panel is left after a refresh, not before", async () => {
    fake.refreshOffer.mockResolvedValue(offer());
    fake.refreshReview.mockResolvedValue(review(item));
    fake.answerReview.mockResolvedValue({
      ok: true,
      data: { answer_id: "a-1", status: "graded", passed: true, state: "learned" },
    });
    const onRefreshed = vi.fn();
    const { unmount } = render(<Offer conceptId="c-1" onRefreshed={onRefreshed} />);
    await userEvent.click(await screen.findByRole("button", { name: "Refresh first" }));
    const [first] = await screen.findAllByRole("radio");
    if (first === undefined) throw new Error("no answer option");
    await userEvent.click(first);
    await userEvent.click(screen.getByRole("button", { name: /guessing/i }));
    await userEvent.click(screen.getByRole("button", { name: "Submit" }));
    await userEvent.click(await screen.findByRole("button", { name: "Finish" }));
    expect(await screen.findByRole("status")).toHaveTextContent("Refreshed Vanishing gradients.");
    expect(screen.getByTestId("refresh-done")).toHaveFocus();
    expect(fake.answerReview).toHaveBeenCalledWith(
      PREREQUISITE,
      "q-1",
      expect.objectContaining({ index: 0 }),
      "unsure",
    );
    expect(onRefreshed).not.toHaveBeenCalled();
    unmount();
    expect(onRefreshed).toHaveBeenCalledTimes(1);
  });

  test("leaving the panel without a refresh does not reload the map", async () => {
    fake.refreshOffer.mockResolvedValue(offer());
    const onRefreshed = vi.fn();
    const { unmount } = render(<Offer conceptId="c-1" onRefreshed={onRefreshed} />);
    await screen.findByTestId("refresh-offer");
    unmount();
    expect(onRefreshed).not.toHaveBeenCalled();
  });
});
