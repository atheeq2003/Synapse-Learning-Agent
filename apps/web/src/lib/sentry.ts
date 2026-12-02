// Sentry options shared by the browser, server and edge runtimes. Reports carry no bodies,
// cookies, headers or user data; they are tagged with the release and the trace id so an error
// can be matched to the API's logs and traces.
import type { ErrorEvent } from "@sentry/nextjs";

import { API_BASE_URL } from "@/lib/config";

// `@sentry/nextjs` does not re-export this type; it is an error event with a fixed `type`.
export type TransactionEvent = Omit<ErrorEvent, "type"> & { type: "transaction" };

export const SENTRY_DSN = process.env.NEXT_PUBLIC_SENTRY_DSN;
export const RELEASE = process.env.NEXT_PUBLIC_RELEASE || "dev";

/** Only the API's origin gets trace headers. */
export function apiOrigin(baseUrl: string = API_BASE_URL): string {
  return new URL(baseUrl).origin;
}

/** Strip everything personal from an error event and add the `release` and `trace_id` tags. */
export function scrubEvent<T extends ErrorEvent>(event: T, release: string = RELEASE): T {
  delete event.request;
  delete event.user;
  delete event.breadcrumbs;
  delete event.extra;
  delete event.server_name;
  const traceId = event.contexts?.trace?.trace_id;
  event.tags = { ...event.tags, release, ...(traceId ? { trace_id: traceId } : {}) };
  // A confirm link carries a token in its query string.
  if (event.transaction) event.transaction = stripUrl(event.transaction);
  if (event.contexts?.trace?.data) {
    event.contexts.trace.data = stripDeep(event.contexts.trace.data) as typeof event.contexts.trace.data;
  }
  return event;
}

/** A URL without its query string and fragment (a confirm link carries a token there). */
export function stripUrl(value: string): string {
  return value.replace(/[?#].*$/s, "");
}

function stripDeep(value: unknown): unknown {
  if (typeof value === "string") return /^(https?:)?\/\/|^\//.test(value) ? stripUrl(value) : value;
  if (Array.isArray(value)) return value.map(stripDeep);
  if (value && typeof value === "object") {
    return Object.fromEntries(Object.entries(value).map(([key, item]) => [key, stripDeep(item)]));
  }
  return value;
}

/** Transactions keep their timing but lose query strings, fragments, user and request data. */
export function scrubTransaction<T extends TransactionEvent>(event: T): T {
  delete event.user;
  if (event.request) {
    delete event.request.headers;
    delete event.request.cookies;
    delete event.request.data;
    delete event.request.query_string;
    if (event.request.url) event.request.url = stripUrl(event.request.url);
  }
  if (event.transaction) event.transaction = stripUrl(event.transaction);
  for (const span of event.spans ?? []) {
    if (span.description) span.description = stripUrl(span.description);
    if (span.data) span.data = stripDeep(span.data) as typeof span.data;
  }
  const trace = event.contexts?.trace;
  if (trace?.data) trace.data = stripDeep(trace.data) as typeof trace.data;
  return event;
}

export function sentryOptions() {
  return {
    dsn: SENTRY_DSN,
    enabled: Boolean(SENTRY_DSN),
    release: RELEASE,
    sendDefaultPii: false,
    tracesSampleRate: 0.1,
    propagateTraceparent: true,
    tracePropagationTargets: [apiOrigin()],
    beforeSend: (event: ErrorEvent) => scrubEvent(event),
    beforeSendTransaction: (event: TransactionEvent) => scrubTransaction(event),
  };
}
