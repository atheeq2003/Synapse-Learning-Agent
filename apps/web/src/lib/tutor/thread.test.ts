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

describe("relate callouts", () => {
  const relate = {
    concept_id: "c-loops",
    concept_name: "Loops",
    message_id: "u-day2",
    topic_id: null,
    topic_name: null,
  };
  const loaded = {
    id: "a1",
    role: "assistant" as const,
    content: "Like loops, except...",
    status: "complete" as const,
    error_code: null,
    created_at: "2026-12-11T10:00:00Z",
    relate,
  };

  test("a stored callout is read with its names, and a reply without one has none", () => {
    const state = run({ type: "loaded", threadId: "t", messages: [loaded, { ...loaded, id: "a2", relate: undefined }] });
    expect(state.messages[0]?.relate).toEqual({
      conceptId: "c-loops",
      conceptName: "Loops",
      messageId: "u-day2",
      topicId: null,
      topicName: null,
    });
    expect(state.messages[1]?.relate).toBeNull();
  });

  test("msg.relate leaves the text alone; the reload brings the names", () => {
    const state = run(
      { type: "loaded", threadId: "t", messages: [] },
      { type: "sending", tempId: "pending-1", content: "Explain", retryId: null },
      { type: "event", tempId: "pending-1", event: start },
      {
        type: "event",
        tempId: "pending-1",
        event: { type: "msg.relate", v: 1, message_id: "a1", anchor_concept_id: "c-loops", anchor_message_id: "u-day2" },
      },
    );
    expect(state.messages.find((m) => m.id === "a1")?.relate).toBeNull();
    const refreshed = reduceThread(state, { type: "refreshed", messages: [loaded] });
    expect(refreshed.messages).toHaveLength(1);
    expect(refreshed.messages[0]?.relate?.conceptName).toBe("Loops");
  });

  test("a dismissed callout is hidden on that reply only", () => {
    const state = run({ type: "loaded", threadId: "t", messages: [loaded, { ...loaded, id: "a2" }] });
    const next = reduceThread(state, { type: "relate-dismissed", messageId: "a1" });
    expect(next.messages.map((m) => m.relate)).toEqual([null, state.messages[1]?.relate]);
  });

  test("a topic that is named when it is another one's", () => {
    const state = run({
      type: "loaded",
      threadId: "t",
      messages: [{ ...loaded, relate: { ...relate, topic_id: "topic-2", topic_name: "Neural nets" } }],
    });
    expect(state.messages[0]?.relate?.topicName).toBe("Neural nets");
  });
});
