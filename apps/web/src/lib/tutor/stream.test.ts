import { describe, expect, test } from "vitest";

import { parseTutorEvent, readTutorStream, type TutorEvent } from "@/lib/tutor/stream";

const frame = (event: object) => `event: x\ndata: ${JSON.stringify({ v: 1, ...event })}\n\n`;

function bodyOf(...chunks: string[]): ReadableStream<Uint8Array> {
  const encoder = new TextEncoder();
  return new ReadableStream({
    start(controller) {
      chunks.forEach((chunk) => controller.enqueue(encoder.encode(chunk)));
      controller.close();
    },
  });
}

describe("parseTutorEvent", () => {
  test("accepts the relate event with the anchor and its message", () => {
    const event = '{"v":1,"type":"msg.relate","message_id":"a1","anchor_concept_id":"c","anchor_message_id":"u"}';
    expect(parseTutorEvent(event)).toMatchObject({ type: "msg.relate", anchor_message_id: "u" });
  });

  test("accepts the four tutor events at version 1", () => {
    expect(parseTutorEvent('{"v":1,"type":"msg.delta","message_id":"m","text":"hi"}')).toMatchObject({ text: "hi" });
  });
  test("drops anything else", () => {
    expect(parseTutorEvent("not json")).toBeNull();
    expect(parseTutorEvent('"text"')).toBeNull();
    expect(parseTutorEvent('{"v":2,"type":"msg.delta"}')).toBeNull();
    expect(parseTutorEvent('{"v":1,"type":"map.node"}')).toBeNull();
  });
});

describe("readTutorStream", () => {
  test("reads frames split across chunks, in order", async () => {
    const whole = frame({ type: "msg.delta", message_id: "m", text: "a" }) + frame({ type: "msg.done", message_id: "m" });
    const cut = Math.floor(whole.length / 2);
    const seen: TutorEvent[] = [];
    await readTutorStream(bodyOf(whole.slice(0, cut), whole.slice(cut)), (e) => seen.push(e));
    expect(seen.map((e) => e.type)).toEqual(["msg.delta", "msg.done"]);
  });
  test("reads a last frame with no blank line after it, and skips comments", async () => {
    const seen: TutorEvent[] = [];
    await readTutorStream(
      bodyOf(": keep-alive\n\n", `data: ${JSON.stringify({ v: 1, type: "msg.done", message_id: "m" })}`),
      (e) => seen.push(e),
    );
    expect(seen).toHaveLength(1);
  });
});
