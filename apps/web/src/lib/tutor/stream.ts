// Reads the tutor's reply stream: `text/event-stream` frames from `POST /v1/threads/{id}/messages`.
// EventSource cannot POST, so the body is read here. Event types come from the generated client.
import type { components } from "@synapse/api-client";

export type TutorEvent = components["schemas"]["TutorStreamEvent"];

const TYPES = new Set<string>(["msg.start", "msg.relate", "msg.delta", "msg.done", "msg.error"]);

/** One frame's `data:` JSON as an event, or null when it is not one the web knows (v 1 only). */
export function parseTutorEvent(data: string): TutorEvent | null {
  try {
    const value: unknown = JSON.parse(data);
    if (typeof value !== "object" || value === null) return null;
    const event = value as { type?: unknown; v?: unknown };
    if (typeof event.type !== "string" || !TYPES.has(event.type) || event.v !== 1) return null;
    return value as TutorEvent;
  } catch {
    return null;
  }
}

/** Calls `onEvent` for each frame of the stream until it ends or `signal` aborts. */
export async function readTutorStream(
  body: ReadableStream<Uint8Array>,
  onEvent: (event: TutorEvent) => void,
): Promise<void> {
  const reader = body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  const flush = (frame: string) => {
    const data = frame
      .split(/\r?\n/)
      .filter((line) => line.startsWith("data:"))
      .map((line) => line.slice(5).replace(/^ /, ""))
      .join("\n");
    if (data === "") return;
    const event = parseTutorEvent(data);
    if (event !== null) onEvent(event);
  };
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    const frames = buffer.split(/\r?\n\r?\n/);
    buffer = frames.pop() ?? "";
    frames.forEach(flush);
  }
  buffer += decoder.decode();
  if (buffer.trim() !== "") flush(buffer);
}
