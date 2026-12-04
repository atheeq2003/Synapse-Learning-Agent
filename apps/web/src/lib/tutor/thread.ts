// The tutor thread as the browser shows it. A pure reducer: it folds what the API sent (the stored
// thread and the reply stream) and never decides anything itself.
import type { MessageOut } from "@/lib/api";
import type { TutorEvent } from "@/lib/tutor/stream";

export type TutorMessage = {
  id: string;
  role: "user" | "assistant";
  content: string;
  status: "complete" | "streaming" | "failed";
  /** The API's code when a reply failed (`provider_error`, ...). */
  errorCode: string | null;
};

export type ThreadState = {
  phase: "loading" | "ready" | "unavailable";
  threadId: string | null;
  messages: readonly TutorMessage[];
  /** True from the send until `msg.done` or `msg.error`: the composer waits. */
  busy: boolean;
  /** Set when a reply finishes: its id, so it is announced once. */
  finished: string | null;
  notice: string | null;
};

export const INITIAL_THREAD: ThreadState = {
  phase: "loading",
  threadId: null,
  messages: [],
  busy: false,
  finished: null,
  notice: null,
};

export type ThreadAction =
  | { type: "loaded"; threadId: string; messages: readonly MessageOut[] }
  | { type: "unavailable" }
  | { type: "sending"; tempId: string; content: string | null; retryId: string | null }
  | { type: "event"; event: TutorEvent; tempId: string | null }
  | { type: "refused"; notice: string; messages?: readonly MessageOut[] }
  | { type: "broken" };

export function fromApi(message: MessageOut): TutorMessage {
  return {
    id: message.id,
    role: message.role,
    content: message.content,
    status: message.status,
    errorCode: message.error_code,
  };
}

const patch = (
  messages: readonly TutorMessage[],
  id: string,
  change: (m: TutorMessage) => TutorMessage,
): readonly TutorMessage[] => messages.map((m) => (m.id === id ? change(m) : m));

export function reduceThread(state: ThreadState, action: ThreadAction): ThreadState {
  switch (action.type) {
    case "loaded":
      return {
        ...state,
        phase: "ready",
        threadId: action.threadId,
        messages: action.messages.map(fromApi),
        busy: false,
        notice: null,
      };
    case "unavailable":
      return { ...state, phase: "unavailable" };
    case "sending": {
      if (action.retryId !== null) {
        return {
          ...state,
          busy: true,
          notice: null,
          finished: null,
          messages: patch(state.messages, action.retryId, (m) => ({
            ...m,
            content: "",
            status: "streaming",
            errorCode: null,
          })),
        };
      }
      return {
        ...state,
        busy: true,
        notice: null,
        finished: null,
        messages: [
          ...state.messages,
          { id: action.tempId, role: "user", content: action.content ?? "", status: "complete", errorCode: null },
        ],
      };
    }
    case "event": {
      const { event } = action;
      switch (event.type) {
        case "msg.start": {
          const known = state.messages.some((m) => m.id === event.message_id);
          const swapped = state.messages.map((m) =>
            m.id === action.tempId ? { ...m, id: event.learner_message_id } : m,
          );
          return {
            ...state,
            messages: known
              ? patch(swapped, event.message_id, (m) => ({ ...m, status: "streaming", content: "" }))
              : [
                  ...swapped,
                  { id: event.message_id, role: "assistant", content: "", status: "streaming", errorCode: null },
                ],
          };
        }
        case "msg.delta":
          return {
            ...state,
            messages: patch(state.messages, event.message_id, (m) => ({ ...m, content: m.content + event.text })),
          };
        case "msg.done":
          return {
            ...state,
            busy: false,
            finished: event.message_id,
            messages: patch(state.messages, event.message_id, (m) => ({ ...m, status: "complete" })),
          };
        case "msg.error":
          return {
            ...state,
            busy: false,
            messages: patch(state.messages, event.message_id, (m) => ({
              ...m,
              status: "failed",
              errorCode: event.code,
            })),
          };
      }
      return state;
    }
    case "refused":
      return {
        ...state,
        busy: false,
        notice: action.notice,
        messages: action.messages
          ? action.messages.map(fromApi)
          : state.messages
              .filter((m) => !m.id.startsWith("pending-"))
              .map((m) => (m.status === "streaming" ? { ...m, status: "failed" as const } : m)),
      };
    case "broken":
      // The connection dropped mid-reply: what arrived stays, marked as stopped.
      return {
        ...state,
        busy: false,
        messages: state.messages.map((m) =>
          m.status === "streaming" ? { ...m, status: "failed", errorCode: "cancelled" } : m,
        ),
      };
  }
}
