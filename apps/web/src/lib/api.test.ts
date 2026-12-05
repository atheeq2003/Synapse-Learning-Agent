import { afterEach, describe, expect, test, vi } from "vitest";

import { createWebApi, readBrowserCookie } from "./api";
import { clearToasts, getToasts } from "./toast";

function problem(status: number, code: string, headers: Record<string, string> = {}) {
  return new Response(
    JSON.stringify({ code, status, title: "t", detail: "d", type: "x", request_id: "r" }),
    { status, headers: { "Content-Type": "application/problem+json", ...headers } },
  );
}

const ME = { id: "1", email: "a@b.test", email_confirmed: true, created_at: "2026-01-01T00:00:00Z" };
const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });

function setup(respond: (request: Request) => Response, cookies: Record<string, string> = {}) {
  const requests: Request[] = [];
  vi.stubGlobal("fetch", async (input: Request) => {
    requests.push(input);
    return respond(input);
  });
  const redirect = vi.fn();
  const api = createWebApi({
    baseUrl: "http://api.test",
    redirect,
    readCookie: (name) => cookies[name],
  });
  return { api, redirect, requests };
}

afterEach(() => {
  vi.unstubAllGlobals();
  clearToasts();
});

describe("toasts from the shared error path", () => {
  test("a 429 shows a toast with the wait", async () => {
    const { api } = setup(() => problem(429, "rate_limited", { "Retry-After": "7" }));
    await api.status();
    expect(getToasts().map((t) => t.message)).toEqual(["Too many requests. Try again in 7 s."]);
  });

  test("budget and breaker refusals show a toast", async () => {
    const { api } = setup(() => problem(402, "budget_exceeded"));
    await api.status();
    expect(getToasts()[0]?.message).toBe("This month's budget would be exceeded.");
    clearToasts();
    const second = setup(() => problem(503, "breaker_open"));
    await second.api.status();
    expect(getToasts()[0]?.message).toMatch(/spending limit/);
  });

  test("other failures and successes show none", async () => {
    const { api } = setup(() => problem(404, "not_found"));
    await api.status();
    expect(getToasts()).toEqual([]);
  });
});

describe("CSRF header", () => {
  test("is sent on unsafe requests", async () => {
    const { api, requests } = setup(() => new Response(null, { status: 204 }), {
      synapse_csrf: "tok",
    });
    await api.signOut();
    expect(requests[0]?.headers.get("X-Synapse-CSRF")).toBe("tok");
  });

  test("is added by the request hook to calls that do not set it themselves", async () => {
    const { api, requests } = setup(() => new Response(null, { status: 204 }), {
      synapse_csrf: "tok",
    });
    await api.confirmEmail("t");
    await api.signUp("a@b.test", "a-long-enough-password");
    expect(requests.map((request) => request.headers.get("X-Synapse-CSRF"))).toEqual(["tok", "tok"]);
  });

  test("is not sent on safe requests", async () => {
    const { api, requests } = setup(() => json({ mode: "self_host", flags: {}, oauth_providers: [] }), {
      synapse_csrf: "tok",
    });
    await api.instance();
    expect(requests[0]?.headers.has("X-Synapse-CSRF")).toBe(false);
  });

  test("is left out when there is no cookie yet", async () => {
    const { api, requests } = setup(() => json(ME));
    await api.signIn("a@b.test", "pw");
    expect(requests[0]?.headers.has("X-Synapse-CSRF")).toBe(false);
  });

  test("reads the cookie from the page", () => {
    document.cookie = "synapse_csrf=abc%3D";
    expect(readBrowserCookie("synapse_csrf")).toBe("abc=");
    expect(readBrowserCookie("missing")).toBeUndefined();
  });
});

describe("401 handling", () => {
  test("a failed sign-out leaves the session marked live, so a later 401 still redirects", async () => {
    const replies = [() => json(ME), () => problem(500, "internal_error"), () => problem(401, "not_authenticated")];
    let calls = 0;
    const { api, redirect } = setup(() => replies[calls++]!());
    await api.me();
    expect((await api.signOut()).ok).toBe(false);
    expect(api.signedIn).toBe(true);
    await api.me();
    expect(redirect).toHaveBeenCalledTimes(1);
  });

  test("signing out on a session that was already revoked redirects", async () => {
    let calls = 0;
    const { api, redirect } = setup(() =>
      calls++ === 0 ? json(ME) : problem(401, "not_authenticated"),
    );
    expect((await api.me()).ok).toBe(true);
    await api.signOut();
    expect(redirect).toHaveBeenCalledTimes(1);
  });

  test("redirects once for a revoked session, with the signed-out reason", async () => {
    let calls = 0;
    const { api, redirect } = setup(() =>
      calls++ === 0 ? json(ME) : problem(401, "not_authenticated"),
    );
    await api.me();
    expect(api.signedIn).toBe(true);
    await api.instance();
    await api.instance();
    expect(redirect).toHaveBeenCalledTimes(1);
    expect(redirect).toHaveBeenCalledWith("/sign-in?reason=signed_out");
  });

  test("a wrong password is not a signed-out session", async () => {
    const { api, redirect } = setup(() => problem(401, "invalid_credentials"));
    const result = await api.signIn("a@b.test", "bad");
    expect(result).toMatchObject({ ok: false, code: "invalid_credentials", status: 401 });
    expect(redirect).not.toHaveBeenCalled();
  });

  test("a signed-out visitor probing /v1/me is not redirected", async () => {
    const { api, redirect } = setup(() => problem(401, "not_authenticated"));
    expect((await api.me()).ok).toBe(false);
    expect(redirect).not.toHaveBeenCalled();
  });
});

describe("results", () => {
  test("a 429 carries the wait in seconds", async () => {
    const { api } = setup(() => problem(429, "rate_limited", { "Retry-After": "42" }));
    expect(await api.signUp("a@b.test", "long enough pw!")).toMatchObject({
      ok: false,
      code: "rate_limited",
      retryAfter: 42,
    });
  });

  test("a network failure is a result, not an exception", async () => {
    vi.stubGlobal("fetch", async () => {
      throw new TypeError("offline");
    });
    const api = createWebApi({ baseUrl: "http://api.test", redirect: vi.fn() });
    expect(await api.confirmEmail("t")).toMatchObject({ ok: false, code: "network_error" });
  });

  test("covers the confirm and resend calls", async () => {
    const { api, requests } = setup(() => new Response(null, { status: 202 }));
    expect((await api.resendConfirmation("a@b.test")).ok).toBe(true);
    expect((await api.confirmEmail("t")).ok).toBe(true);
    expect(requests.map((r) => new URL(r.url).pathname)).toEqual([
      "/v1/auth/confirm-email/resend",
      "/v1/auth/confirm-email",
    ]);
  });
});

describe("me and the signed-in flag", () => {
  test("a transient failure keeps the flag, so a later 401 still redirects", async () => {
    const answers = [json(ME), problem(503, "internal_error"), problem(401, "not_authenticated")];
    let i = 0;
    const { api, redirect } = setup(() => answers[i++]!);
    await api.me();
    await api.me();
    expect(api.signedIn).toBe(true);
    await api.instance();
    expect(redirect).toHaveBeenCalledWith("/sign-in?reason=signed_out");
  });

  test("a 401 clears the flag", async () => {
    const answers = [json(ME), problem(401, "not_authenticated")];
    let i = 0;
    const { api } = setup(() => answers[i++]!);
    await api.me();
    await api.me();
    expect(api.signedIn).toBe(false);
  });
});
