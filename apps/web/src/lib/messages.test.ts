import { expect, test } from "vitest";

import {
  ACCOUNT_DELETING_MESSAGE,
  failureText,
  oauthRefusalText,
  toastFor,
  waitText,
} from "./messages";

const fail = (code: string, retryAfter: number | null = null) => ({
  ok: false as const,
  code,
  retryAfter,
  status: 400,
});

test("a rate limit says how long to wait", () => {
  expect(failureText(fail("rate_limited", 30))).toBe("Too many attempts. Try again in 30 seconds.");
  expect(failureText(fail("rate_limited", 120))).toBe("Too many attempts. Try again in 2 minutes.");
  expect(failureText(fail("rate_limited"))).toBe("Too many attempts. Try again in a moment.");
  expect(waitText(1)).toBe("1 second");
  expect(waitText(61)).toBe("2 minutes");
  expect(waitText(60)).toBe("1 minute");
});

test("wrong credentials get one generic message", () => {
  expect(failureText(fail("invalid_credentials"))).toBe("Email or password is wrong.");
});

test("an unknown code gets a plain fallback", () => {
  expect(failureText(fail("something_new"))).toBe("Something went wrong. Try again.");
});

test("microcopy has no exclamation marks", () => {
  const codes = [
    "invalid_credentials",
    "validation_failed",
    "token_invalid",
    "token_expired",
    "token_used",
    "oauth_failed",
    "oauth_email_in_use",
    "oauth_account_in_use",
    "network_error",
    "x",
  ];
  for (const code of codes) expect(failureText(fail(code))).not.toMatch(/!/);
});

test("a 429 toast names the Retry-After wait in seconds", () => {
  expect(toastFor(fail("rate_limited", 12))).toEqual({
    message: "Too many requests. Try again in 12 s.",
    actions: [],
  });
  expect(toastFor(fail("rate_limited"))?.message).toBe("Too many requests. Try again in a moment.");
  expect(toastFor(fail("rate_limited", 0))?.message).toBe(
    "Too many requests. Try again in a moment.",
  );
});

test("a budget that would be exceeded offers a key or self-hosting", () => {
  expect(toastFor(fail("budget_exceeded"))).toEqual({
    message: "This month's budget would be exceeded.",
    actions: ["Add your own key", "Self-host"],
  });
});

test("an open breaker or a used-up map allowance gets a plain toast", () => {
  expect(toastFor(fail("breaker_open"))).toEqual({
    message: "Synapse has reached its spending limit for today. Cached maps still work.",
    actions: [],
  });
  expect(toastFor(fail("map_allowance_exceeded"))?.message).toMatch(/new maps/);
});

test("other failures have no toast, and the new codes have screen text", () => {
  expect(toastFor(fail("validation_failed"))).toBeNull();
  expect(failureText(fail("breaker_open"))).toMatch(/spending limit/);
  expect(failureText(fail("map_allowance_exceeded"))).toMatch(/new maps/);
});

test("the sign-in refusal and the landing page say the same thing", () => {
  expect(failureText(fail("account_deleting"))).toBe(ACCOUNT_DELETING_MESSAGE);
  expect(oauthRefusalText("account_deleting")).toBe(ACCOUNT_DELETING_MESSAGE);
  expect(ACCOUNT_DELETING_MESSAGE).toBe(
    "Your account is being deleted. This finishes within 24 hours.",
  );
});
