import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, test, vi } from "vitest";

const fake = vi.hoisted(() => ({ relateFeedback: vi.fn() }));
vi.mock("@/lib/api", async (original) => ({
  ...(await original<typeof import("@/lib/api")>()),
  api: () => fake,
}));

import { RelateCallout } from "@/components/tutor/relate-callout";
import type { TutorRelate } from "@/lib/tutor/thread";

const relate: TutorRelate = {
  conceptId: "c-loops",
  conceptName: "Loops",
  messageId: "u-day2",
  topicId: null,
  topicName: null,
};

beforeEach(() => vi.clearAllMocks());

describe("RelateCallout", () => {
  test("names the familiar concept and opens it on click", async () => {
    const onOpen = vi.fn();
    render(<RelateCallout messageId="a1" relate={relate} onOpen={onOpen} onDismissed={() => undefined} />);
    await userEvent.click(screen.getByRole("button", { name: "Builds on: Loops" }));
    expect(onOpen).toHaveBeenCalledWith(relate);
  });

  test("not helpful is stored with a key, then the callout is hidden", async () => {
    fake.relateFeedback.mockResolvedValue({ ok: true, data: undefined });
    const onDismissed = vi.fn();
    render(<RelateCallout messageId="a1" relate={relate} onOpen={() => undefined} onDismissed={onDismissed} />);
    await userEvent.click(screen.getByRole("button", { name: "Not helpful" }));
    await waitFor(() => expect(onDismissed).toHaveBeenCalledTimes(1));
    const [messageId, body] = fake.relateFeedback.mock.calls[0] as [string, { idempotencyKey: string }];
    expect(messageId).toBe("a1");
    expect(body.idempotencyKey.length).toBeGreaterThanOrEqual(8);
  });

  test("after not helpful, focus stays on the reply the callout belonged to", async () => {
    fake.relateFeedback.mockResolvedValue({ ok: true, data: undefined });
    render(
      <div data-message-id="a1" tabIndex={-1}>
        <RelateCallout messageId="a1" relate={relate} onOpen={() => undefined} onDismissed={() => undefined} />
      </div>,
    );
    await userEvent.click(screen.getByRole("button", { name: "Not helpful" }));
    await waitFor(() => expect(document.querySelector('[data-message-id="a1"]')).toHaveFocus());
  });

  test("a failed save says so and keeps the callout", async () => {
    fake.relateFeedback.mockResolvedValue({ ok: false, status: 500, code: "internal", message: "x" });
    const onDismissed = vi.fn();
    render(<RelateCallout messageId="a1" relate={relate} onOpen={() => undefined} onDismissed={onDismissed} />);
    await userEvent.click(screen.getByRole("button", { name: "Not helpful" }));
    expect(await screen.findByRole("alert")).toBeInTheDocument();
    expect(onDismissed).not.toHaveBeenCalled();
  });
});
