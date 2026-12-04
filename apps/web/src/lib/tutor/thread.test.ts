import { describe, expect, test } from "vitest";

import { INITIAL_THREAD, type ThreadState, reduceThread } from "@/lib/tutor/thread";


function run(...actions: Parameters<typeof reduceThread>[1][]): ThreadState {
  return actions.reduce(reduceThread, INITIAL_THREAD);
}
const start = { type: "msg.start", v: 1, thread_id: "t", learner_message_id: "u1", message_id: "a1" } as const;

describe("thread reducer", () => {
  test("streams a reply into one message and finishes it", () => {
    const state = run(
      { type: "loaded", threadId: "t", messages: [] },
      { type: "sending", tempId: "pending-1", content: "Explain", retryId: null },
      { type: "event", tempId: "pending-1", event: start },
      { type: "event", tempId: "pending-1", event: { type: "msg.delta", v: 1, message_id: "a1", text: "Hel" } },
      { type: "event", tempId: "pending-1", event: { type: "msg.delta", v: 1, message_id: "a1", text: "lo" } },
    );
    expect(state.busy).toBe(true);
    expect(state.messages.map((m) => [m.id, m.content, m.status])).toEqual([
      ["u1", "Explain", "complete"],
      ["a1", "Hello", "streaming"],
    ]);
    const done = reduceThread(state, { type: "event", tempId: "pending-1", event: { type: "msg.done", v: 1, message_id: "a1" } });
    expect(done.busy).toBe(false);
    expect(done.finished).toBe("a1");
    expect(done.messages[1]?.status).toBe("complete");
  });

  test("an error keeps the partial text and a retry restarts the same message", () => {
    const failed = run(
      { type: "loaded", threadId: "t", messages: [] },
      { type: "sending", tempId: "pending-1", content: "Explain", retryId: null },
      { type: "event", tempId: "pending-1", event: start },
      { type: "event", tempId: "pending-1", event: { type: "msg.delta", v: 1, message_id: "a1", text: "Part" } },
      { type: "event", tempId: "pending-1", event: { type: "msg.error", v: 1, message_id: "a1", code: "provider_error" } },
    );
    expect(failed.messages[1]).toMatchObject({ content: "Part", status: "failed", errorCode: "provider_error" });
    const retrying = reduceThread(failed, { type: "sending", tempId: "pending-2", content: null, retryId: "a1" });
    expect(retrying.messages).toHaveLength(2);
    expect(retrying.messages[1]).toMatchObject({ id: "a1", content: "", status: "streaming" });
    const restarted = reduceThread(retrying, { type: "event", tempId: "pending-2", event: start });
    expect(restarted.messages).toHaveLength(2);
  });

  test("a refusal removes the unsent message and shows the notice", () => {
    const state = run(
      { type: "loaded", threadId: "t", messages: [] },
      { type: "sending", tempId: "pending-1", content: "Hi", retryId: null },
      { type: "refused", notice: "Wait" },
    );
    expect(state).toMatchObject({ busy: false, notice: "Wait", messages: [] });
  });

  test("a dropped connection marks the streaming reply as stopped", () => {
    const state = run(
      { type: "loaded", threadId: "t", messages: [] },
      { type: "sending", tempId: "pending-1", content: "Hi", retryId: null },
      { type: "event", tempId: "pending-1", event: start },
      { type: "broken" },
    );
    expect(state.busy).toBe(false);
    expect(state.messages[1]?.status).toBe("failed");
  });

  test("an unavailable thread is shown as such", () => {
    expect(run({ type: "unavailable" }).phase).toBe("unavailable");
  });
});
