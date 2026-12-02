import { expect, test } from "vitest";

import { failureText, waitText } from "./messages";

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
