import type { ErrorEvent } from "@sentry/nextjs";
import { describe, expect, test } from "vitest";

import { apiOrigin, scrubEvent, scrubTransaction, sentryOptions, type TransactionEvent } from "./sentry";

describe("Sentry options", () => {
  test("propagate traceparent to the API origin only", () => {
    const options = sentryOptions();
    expect(options.propagateTraceparent).toBe(true);
    expect(options.tracePropagationTargets).toEqual([apiOrigin()]);
    expect(options.sendDefaultPii).toBe(false);
  });

  test("the API origin drops the path", () => {
    expect(apiOrigin("https://api.example.com/v1")).toBe("https://api.example.com");
  });

  test("beforeSend scrubs", () => {
    const event = { message: "x", user: { email: "a@b.test" } } as unknown as ErrorEvent;
    expect(sentryOptions().beforeSend(event)).not.toHaveProperty("user");
  });
});

describe("scrubEvent", () => {
  const event = {
    message: "boom",
    request: { url: "http://x", cookies: { a: "b" }, headers: { cookie: "s" }, data: { password: "p" } },
    user: { email: "a@b.test", ip_address: "1.2.3.4" },
    breadcrumbs: [{ message: "typed hello" }],
    extra: { note: "n" },
    server_name: "host",
    contexts: { trace: { trace_id: "0af7651916cd43dd8448eb211c80319c", span_id: "b7ad6b7169203331" } },
  } as unknown as ErrorEvent;

  test("keeps no request, user, breadcrumbs or extras", () => {
    const scrubbed = scrubEvent({ ...event }, "1.2.3");
    for (const key of ["request", "user", "breadcrumbs", "extra", "server_name"]) {
      expect(scrubbed).not.toHaveProperty(key);
    }
    expect(JSON.stringify(scrubbed)).not.toMatch(/a@b\.test|1\.2\.3\.4|password|cookie/);
  });

  test("tags the release and the trace id", () => {
    const scrubbed = scrubEvent({ ...event }, "1.2.3");
    expect(scrubbed.tags).toEqual({ release: "1.2.3", trace_id: "0af7651916cd43dd8448eb211c80319c" });
  });

  test("strips a confirm token from the transaction name and trace data", () => {
    const scrubbed = scrubEvent(
      {
        message: "x",
        transaction: "/confirm?token=secret",
        contexts: { trace: { trace_id: "t", span_id: "s", data: { "http.url": "https://web.test/confirm?token=secret" } } },
      } as unknown as ErrorEvent,
      "r",
    );
    expect(JSON.stringify(scrubbed)).not.toContain("secret");
  });

  test("tags the release alone when there is no trace", () => {
    expect(scrubEvent({ message: "x" } as unknown as ErrorEvent, "r").tags).toEqual({ release: "r" });
  });
});

describe("scrubTransaction", () => {
  const transaction = () =>
    ({
      type: "transaction",
      transaction: "/confirm?token=secret",
      user: { id: "1" },
      request: {
        url: "https://app.test/confirm?token=secret#frag",
        query_string: "token=secret",
        headers: { cookie: "s" },
        cookies: { a: "b" },
      },
      spans: [
        { description: "GET https://api.test/v1/x?token=secret", data: { url: "https://api.test/v1/x?token=secret", n: 1 } },
      ],
      contexts: { trace: { trace_id: "t", data: { "http.url": "https://app.test/confirm?token=secret" } } },
    }) as unknown as TransactionEvent;

  test("drops query strings, fragments, user and request headers and cookies", () => {
    const scrubbed = scrubTransaction(transaction());
    expect(JSON.stringify(scrubbed)).not.toMatch(/secret|frag|cookie/);
    expect(scrubbed.request?.url).toBe("https://app.test/confirm");
    expect(scrubbed.transaction).toBe("/confirm");
    expect(scrubbed).not.toHaveProperty("user");
    expect(scrubbed.spans?.[0]?.data).toEqual({ url: "https://api.test/v1/x", n: 1 });
  });

  test("is wired into the options", () => {
    expect(JSON.stringify(sentryOptions().beforeSendTransaction(transaction()))).not.toMatch(/secret/);
  });

  test("copes with an event that has no request or spans", () => {
    expect(scrubTransaction({ type: "transaction" } as unknown as TransactionEvent)).toBeTruthy();
  });
});
