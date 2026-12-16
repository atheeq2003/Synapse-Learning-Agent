// Microcopy (EXPERIENCE.md, Voice and Tone): short, direct, no exclamation marks, no emoji.
// Screens branch on a problem's `code`, never on its title or detail.
import type { Result } from "@/lib/api";
import { DEMO_WRITE_TOOLTIP } from "@/lib/demo";

export const SIGNED_OUT_MESSAGE = "You were signed out from another session.";
/** Shown on the landing page after a deletion request, and on sign-in during the window. */
export const ACCOUNT_DELETING_MESSAGE =
  "Your account is being deleted. This finishes within 24 hours.";
/** The `reason` on `/` that makes the landing page show the message above. */
export const ACCOUNT_DELETING_REASON = "account_deleting";
export const OAUTH_IN_USE_MESSAGE =
  "An account with this email exists. Sign in with your existing method to link this provider.";

export function waitText(seconds: number): string {
  if (seconds < 60) return `${seconds} second${seconds === 1 ? "" : "s"}`;
  const minutes = Math.ceil(seconds / 60);
  return `${minutes} minute${minutes === 1 ? "" : "s"}`;
}

type Failure = Extract<Result<unknown>, { ok: false }>;

const BY_CODE: Record<string, string> = {
  invalid_credentials: "Email or password is wrong.",
  validation_failed: "Check the email and password. A password has 12 to 128 characters.",
  token_invalid: "This link doesn't work. Ask for a new one.",
  token_expired: "This link has expired. Ask for a new one.",
  token_used: "This link was already used. Sign in.",
  oauth_failed: "Sign-in with the provider didn't finish. Try again.",
  oauth_email_in_use: OAUTH_IN_USE_MESSAGE,
  oauth_account_in_use: "That account is linked to another Synapse account.",
  account_deleting: ACCOUNT_DELETING_MESSAGE,
  deletion_not_confirmed: "Type delete to confirm.",
  session_is_current: "This is the session you are using. Sign out instead.",
  network_error: "Can't reach Synapse. Check your connection and try again.",
  breaker_open: "Synapse has reached its spending limit for today. Cached maps still work.",
  demo_read_only: DEMO_WRITE_TOOLTIP,
  demo_unavailable: "The demo is not available right now. Try again later.",
  map_allowance_exceeded: "You have used today's new maps. Maps already built still open.",
  budget_exceeded: "This month's budget would be exceeded.",
  probe_not_ready: "The check is not ready yet. Try again in a moment.",
  invalid_answer: "That answer does not fit this question.",
  explain_back_unavailable: "There is nothing to check an explanation against for this concept yet.",
  grader_unavailable: "Grading is not available right now. Nothing was recorded. Try again in a moment.",
  message_not_finished: "That reply is not finished yet.",
  unknown_block: "That analogy is no longer in the message.",
  idempotency_key_in_use: "That rating could not be saved. Try again.",
  byo_key_format: "That does not look like a provider key. Check it and try again.",
  byo_keys_unavailable: "Saving your own LLM key is not set up on this instance.",
  byo_key_invalid: "Your Anthropic key was rejected by the provider. Check it and save it again.",
  byo_key_out_of_credit: "Your Anthropic key has no credit left. Add credit or use another key.",
  byo_key_unreadable: "Your saved Anthropic key could not be read. Delete it and save it again.",
  byo_key_unavailable: "Your Anthropic key cannot be used on this instance right now. Try again later.",
  reminder_link_invalid: "This link is not valid. Turn reminders off in Settings instead.",
  map_not_ready: "The map is still being built. Try again when it is ready.",
};

/** A short message with optional actions, for the toast host. */
export type Toast = { message: string; actions: readonly string[] };

export const BUDGET_EXCEEDED_ACTIONS = ["Add your own key", "Self-host"] as const;

/** The toast a failed call shows, or null when the screen words the failure itself. A 429 shows
 *  the wait from `Retry-After`; "budget would be exceeded" offers the two ways out. */
export function toastFor(failure: Failure): Toast | null {
  if (failure.code === "rate_limited") {
    const wait =
      failure.retryAfter !== null && failure.retryAfter > 0 ? `${failure.retryAfter} s` : "a moment";
    return { message: `Too many requests. Try again in ${wait}.`, actions: [] };
  }
  if (failure.code === "budget_exceeded") {
    return { message: BY_CODE.budget_exceeded ?? "", actions: BUDGET_EXCEEDED_ACTIONS };
  }
  return null;
}

const OAUTH_REFUSALS = new Set([
  "oauth_failed",
  "oauth_email_in_use",
  "oauth_account_in_use",
  "account_deleting",
]);

/** The message for the `error` the API puts on `/sign-in` after a refused provider sign-in. */
export function oauthRefusalText(code: string | null): string | null {
  return code !== null && OAUTH_REFUSALS.has(code) ? (BY_CODE[code] ?? null) : null;
}

export function failureText(failure: Failure): string {
  if (failure.code === "rate_limited") {
    return failure.retryAfter === null
      ? "Too many attempts. Try again in a moment."
      : `Too many attempts. Try again in ${waitText(failure.retryAfter)}.`;
  }
  return BY_CODE[failure.code] ?? "Something went wrong. Try again.";
}
