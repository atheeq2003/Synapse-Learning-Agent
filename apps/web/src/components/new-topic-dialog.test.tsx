import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, test, vi } from "vitest";

import type { Result, TopicResolved } from "@/lib/api";
import { isNewTopicShortcut } from "@/lib/new-topic";

const fake = vi.hoisted(() => ({
  createTopic: vi.fn(),
  chooseSense: vi.fn(),
  saveCalibration: vi.fn(),
  resendConfirmation: vi.fn(),
}));
vi.mock("@/lib/api", async (original) => ({
  ...(await original<typeof import("@/lib/api")>()),
  api: () => fake,
}));

import { NewTopicDialog } from "./new-topic-dialog";

const resolved = (
  over: Partial<TopicResolved> = {},
): Result<TopicResolved> => ({
  ok: true,
  data: {
    topic_id: "t1",
    status: "resolved",
    concept_id: "c1",
    name: "RNN",
    senses: [],
    map_status: "started",
    ...over,
  },
});
const failure = (code: string, status = 422): Result<never> => ({
  ok: false,
  code,
  retryAfter: null,
  status,
});

function open(over: { emailConfirmed?: boolean } = {}) {
  const onMap = vi.fn();
  const onOpenChange = vi.fn();
  render(
    <NewTopicDialog
      open
      onOpenChange={onOpenChange}
      email="dana@example.test"
      emailConfirmed={over.emailConfirmed ?? true}
      onMap={onMap}
    />,
  );
  return { onMap, onOpenChange };
}

async function type(topic: string) {
  await userEvent.type(screen.getByLabelText("Topic"), `${topic}{Enter}`);
}

beforeEach(() => vi.resetAllMocks());

describe("looking up", () => {
  test("shows Looking up while the API works, then the first calibration question", async () => {
    let finish: (value: Result<TopicResolved>) => void = () => {};
    fake.createTopic.mockReturnValue(
      new Promise((resolve) => (finish = resolve)),
    );
    open();
    await type("RNN");
    expect(await screen.findByText("Looking up RNN…")).toBeInTheDocument();
    finish(resolved());
    expect(await screen.findByText("Question 1 of 3")).toBeInTheDocument();
  });

  test("an ambiguous topic shows radio cards and then calibration", async () => {
    fake.createTopic.mockResolvedValue(
      resolved({
        status: "needs_sense",
        concept_id: null,
        name: null,
        senses: [
          {
            index: 0,
            name: "Transformer (ML)",
            description: "Attention models",
          },
          {
            index: 1,
            name: "Transformer (power)",
            description: "Electrical devices",
          },
        ],
      }),
    );
    fake.chooseSense.mockResolvedValue(resolved());
    open();
    await type("transformers");
    await userEvent.click(
      await screen.findByRole("radio", { name: /Transformer \(power\)/ }),
    );
    await userEvent.click(screen.getByRole("button", { name: "Continue" }));
    expect(fake.chooseSense).toHaveBeenCalledWith("t1", 1);
    expect(await screen.findByText("Question 1 of 3")).toBeInTheDocument();
  });

  test("a refused topic shows the policy link and no retry", async () => {
    fake.createTopic.mockResolvedValue(failure("topic_refused"));
    open();
    await type("something");
    expect(
      await screen.findByText("Synapse can't build a map for this topic."),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("link", { name: "Read the content policy" }),
    ).toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: /try again|retry|look up/i }),
    ).toBeNull();
  });

  test("the new-map limit shows its message", async () => {
    fake.createTopic.mockResolvedValue(failure("map_allowance_exceeded", 429));
    open();
    await type("RNN");
    expect(
      await screen.findByText(
        /Try again tomorrow, or pick a topic that already has a map/,
      ),
    ).toBeInTheDocument();
  });

  test("another failure keeps the input and says what happened", async () => {
    fake.createTopic.mockResolvedValue(failure("breaker_open", 503));
    open();
    await type("RNN");
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "spending limit",
    );
    expect(screen.getByLabelText("Topic")).toBeEnabled();
  });
});

describe("calibration", () => {
  async function toCalibration() {
    fake.createTopic.mockResolvedValue(resolved());
    const handlers = open();
    await type("RNN");
    await screen.findByText("Question 1 of 3");
    return handlers;
  }

  test("sends the picked option ids and opens the map", async () => {
    fake.saveCalibration.mockResolvedValue({
      ok: true,
      data: { topic_id: "t1", shown_depth: 2, skipped: false },
    });
    const { onMap, onOpenChange } = await toCalibration();
    await userEvent.click(
      screen.getByRole("radio", { name: "A quick overview" }),
    );
    await userEvent.click(screen.getByRole("button", { name: "Next" }));
    expect(screen.getByText("Question 2 of 3")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("radio", { name: "Other" }));
    await userEvent.click(screen.getByRole("button", { name: "Next" }));
    await userEvent.click(
      screen.getByRole("radio", { name: "A balanced map" }),
    );
    await userEvent.click(screen.getByRole("button", { name: "Finish" }));
    await waitFor(() => expect(onMap).toHaveBeenCalledWith("t1"));
    expect(fake.saveCalibration).toHaveBeenCalledWith("t1", {
      goal: "overview",
      background: "other",
      depth: "balanced",
    });
    expect(onOpenChange).toHaveBeenCalledWith(false);
  });

  test("Skip saves no answers", async () => {
    fake.saveCalibration.mockResolvedValue({
      ok: true,
      data: { topic_id: "t1", shown_depth: 2, skipped: true },
    });
    const { onMap } = await toCalibration();
    await userEvent.click(screen.getByRole("button", { name: "Skip" }));
    await waitFor(() => expect(onMap).toHaveBeenCalledWith("t1"));
    expect(fake.saveCalibration).toHaveBeenCalledWith("t1", {});
  });

  test("Next waits for an answer", async () => {
    await toCalibration();
    expect(screen.getByRole("button", { name: "Next" })).toBeDisabled();
  });

  test("a failed save stays on the question and says so", async () => {
    fake.saveCalibration.mockResolvedValue(failure("network_error", 0));
    const { onMap } = await toCalibration();
    await userEvent.click(screen.getByRole("button", { name: "Skip" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Can't reach Synapse",
    );
    expect(onMap).not.toHaveBeenCalled();
  });
});

describe("unconfirmed email", () => {
  test("disables the input and offers Resend link", async () => {
    fake.resendConfirmation.mockResolvedValue({ ok: true, data: null });
    open({ emailConfirmed: false });
    expect(screen.getByLabelText("Topic")).toBeDisabled();
    expect(
      screen.getByText(/Confirm your email to start a map\./),
    ).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Resend link" }));
    expect(fake.resendConfirmation).toHaveBeenCalledWith("dana@example.test");
    expect(await screen.findByText("Link sent.")).toBeInTheDocument();
    expect(fake.createTopic).not.toHaveBeenCalled();
  });
});

describe("the N shortcut", () => {
  const key = (over: Partial<Parameters<typeof isNewTopicShortcut>[0]>) =>
    isNewTopicShortcut({
      key: "n",
      ctrlKey: false,
      metaKey: false,
      altKey: false,
      target: document.body,
      ...over,
    });

  test("fires on a plain N", () => expect(key({})).toBe(true));
  test("ignores other keys and modifiers", () => {
    expect(key({ key: "m" })).toBe(false);
    expect(key({ ctrlKey: true })).toBe(false);
    expect(key({ metaKey: true })).toBe(false);
  });
  test("ignores typing in a field", () => {
    expect(key({ target: document.createElement("input") })).toBe(false);
    expect(key({ target: document.createElement("textarea") })).toBe(false);
  });
});
