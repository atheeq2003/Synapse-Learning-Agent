import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, test, vi } from "vitest";

const fake = vi.hoisted(() => ({
  openThread: vi.fn(),
  getThread: vi.fn(),
  sendMessage: vi.fn(),
  // No refresh is offered unless a test says so.
  refreshOffer: vi.fn(() => Promise.resolve({ ok: true, data: { offer: null } })),
  // No instance answer: the panel's reduced-mode note stays hidden.
  instance: vi.fn(() => Promise.resolve({ ok: false, code: "unavailable", retryAfter: null, status: 503 })),
}));
vi.mock("@/lib/api", async (original) => ({
  ...(await original<typeof import("@/lib/api")>()),
  api: () => fake,
}));

import { TutorPanel } from "@/components/tutor/tutor-panel";

const encoder = new TextEncoder();
const frame = (event: object) => encoder.encode(`event: e\ndata: ${JSON.stringify({ v: 1, ...event })}\n\n`);

/** A reply stream the test feeds by hand. */
function controlled() {
  let controller!: ReadableStreamDefaultController<Uint8Array>;
  const body = new ReadableStream<Uint8Array>({ start: (c) => void (controller = c) });
  return {
    result: { ok: true as const, data: body },
    push: (event: object) => controller.enqueue(frame(event)),
    end: () => controller.close(),
  };
}
const start = { type: "msg.start", thread_id: "t1", learner_message_id: "u1", message_id: "a1" };
const thread = (messages: object[] = []) => ({ ok: true, data: { id: "t1", concept_id: "c1", messages } });
const stored = (id: string, role: string, content: string, status = "complete") => ({
  id,
  role,
  content,
  status,
  error_code: null,
  created_at: "2026-12-05T10:00:00Z",
});

function setup() {
  const onClose = vi.fn();
  render(<TutorPanel conceptId="c1" name="Loops" onClose={onClose} />);
  return { onClose };
}

beforeEach(() => {
  vi.clearAllMocks();
  Object.defineProperty(window.navigator, "onLine", { value: true, configurable: true });
});

describe("TutorPanel", () => {
  test("a new thread streams its first explanation, captioned and announced once", async () => {
    const reply = controlled();
    fake.openThread.mockResolvedValue(thread());
    fake.sendMessage.mockResolvedValue(reply.result);
    setup();
    expect(screen.getByTestId("tutor-skeleton")).toBeInTheDocument();
    await waitFor(() => expect(fake.sendMessage).toHaveBeenCalledTimes(1));
    expect(fake.sendMessage.mock.calls[0]?.[1]).toMatchObject({ content: expect.stringContaining("Loops") });

    await act(async () => {
      reply.push(start);
      reply.push({ type: "msg.delta", message_id: "a1", text: "A loop **repeats**." });
    });
    expect(await screen.findByText("repeats")).toBeInTheDocument();
    expect(screen.getByTestId("tutor-messages")).toHaveAttribute("aria-busy", "true");
    expect(screen.getByTestId("tutor-live")).toBeEmptyDOMElement();
    expect(screen.getByRole("button", { name: "Send" })).toBeDisabled();

    await act(async () => {
      reply.push({ type: "msg.done", message_id: "a1" });
      reply.end();
    });
    await waitFor(() => expect(screen.getByTestId("tutor-messages")).toHaveAttribute("aria-busy", "false"));
    expect(screen.getByTestId("tutor-live")).toHaveTextContent("A loop **repeats**.");
    expect(screen.getByText("AI-generated")).toBeInTheDocument();
    expect(screen.getAllByText("AI-generated")).toHaveLength(1);
  });

  test("an existing thread resumes without a new explanation", async () => {
    fake.openThread.mockResolvedValue(thread([stored("u1", "user", "Hi"), stored("a1", "assistant", "Hello there")]));
    setup();
    expect(await screen.findByText("Hello there")).toBeInTheDocument();
    expect(fake.sendMessage).not.toHaveBeenCalled();
  });

  test("a provider error keeps the partial text and Retry continues the same message", async () => {
    const failing = controlled();
    fake.openThread.mockResolvedValue(thread());
    fake.sendMessage.mockResolvedValueOnce(failing.result);
    setup();
    await waitFor(() => expect(fake.sendMessage).toHaveBeenCalled());
    await act(async () => {
      failing.push(start);
      failing.push({ type: "msg.delta", message_id: "a1", text: "Half an" });
      failing.push({ type: "msg.error", message_id: "a1", code: "provider_error" });
      failing.end();
    });
    expect(await screen.findByText("The tutor stopped. Retry.")).toBeInTheDocument();
    expect(screen.getByText("Half an")).toBeInTheDocument();

    const again = controlled();
    fake.sendMessage.mockResolvedValueOnce(again.result);
    await userEvent.click(screen.getByRole("button", { name: "Retry" }));
    expect(fake.sendMessage.mock.calls[1]?.[1]).toEqual({ retryMessageId: "a1" });
    await act(async () => {
      again.push(start);
      again.push({ type: "msg.delta", message_id: "a1", text: "Full answer" });
      again.push({ type: "msg.done", message_id: "a1" });
      again.end();
    });
    await waitFor(() => expect(screen.getByTestId("tutor-live")).toHaveTextContent("Full answer"));
    expect(within(screen.getByTestId("tutor-messages")).getByText("Full answer")).toBeInTheDocument();
    expect(screen.queryByText("The tutor stopped. Retry.")).toBeNull();
    expect(screen.queryByText("Half an")).toBeNull();
  });

  test("Enter sends, Shift+Enter adds a line, and it waits for msg.done", async () => {
    fake.openThread.mockResolvedValue(thread([stored("u1", "user", "Hi"), stored("a1", "assistant", "Hello")]));
    const reply = controlled();
    fake.sendMessage.mockResolvedValue(reply.result);
    setup();
    const box = await screen.findByLabelText("Message the tutor");
    await userEvent.type(box, "first{Shift>}{Enter}{/Shift}second");
    expect(box).toHaveValue("first\nsecond");
    await userEvent.type(box, "{Enter}");
    await waitFor(() => expect(fake.sendMessage).toHaveBeenCalledWith("t1", { content: "first\nsecond" }, expect.anything()));
    expect(box).toHaveValue("");

    // Still streaming: a second Enter sends nothing.
    await userEvent.type(box, "more{Enter}");
    expect(fake.sendMessage).toHaveBeenCalledTimes(1);
    await act(async () => {
      reply.push({ ...start, message_id: "a2", learner_message_id: "u2" });
      reply.push({ type: "msg.done", message_id: "a2" });
      reply.end();
    });
    await waitFor(() => expect(screen.getByRole("button", { name: "Send" })).toBeEnabled());
  });

  test("offline shows the banner and turns the composer off", async () => {
    Object.defineProperty(window.navigator, "onLine", { value: false, configurable: true });
    fake.openThread.mockResolvedValue(thread([stored("u1", "user", "Hi"), stored("a1", "assistant", "Hello")]));
    setup();
    expect(await screen.findByTestId("offline-banner")).toBeInTheDocument();
    expect(screen.getByLabelText("Message the tutor")).toBeDisabled();
  });

  test("stream_in_progress waits and reloads the thread", async () => {
    fake.openThread.mockResolvedValue(thread([stored("u1", "user", "Hi"), stored("a1", "assistant", "Hello")]));
    fake.sendMessage.mockResolvedValue({ ok: false, code: "stream_in_progress", retryAfter: null, status: 409 });
    fake.getThread.mockResolvedValue(thread([stored("u1", "user", "Hi"), stored("a1", "assistant", "Hello")]));
    setup();
    await userEvent.type(await screen.findByLabelText("Message the tutor"), "again{Enter}");
    expect(await screen.findByText("The tutor is still replying. Wait a moment.")).toBeInTheDocument();
  });

  test("a thread that cannot open says so", async () => {
    fake.openThread.mockResolvedValue({ ok: false, code: "not_found", retryAfter: null, status: 404 });
    setup();
    expect(await screen.findByRole("alert")).toHaveTextContent("could not open");
  });

  test("Esc closes the panel and takes focus on open", async () => {
    fake.openThread.mockResolvedValue(thread([stored("u1", "user", "Hi"), stored("a1", "assistant", "Hello")]));
    const { onClose } = setup();
    expect(screen.getByTestId("tutor-panel")).toHaveFocus();
    await userEvent.keyboard("{Escape}");
    expect(onClose).toHaveBeenCalled();
  });
});
