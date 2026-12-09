// How the access log words an event, a result and a time. Pure, so tests need no browser.

/** Plain words for each event the API can return. An event name not in this map shows as "Other event". */
const EVENT_TEXT = new Map<string, string>(Object.entries({
  sign_in: "Sign-in",
  session_created: "New session started",
  session_revoked: "Session signed out",
  password_changed: "Password changed",
  email_changed: "Email changed",
  oauth_linked: "Sign-in provider linked",
  account_deletion_requested: "Account deletion requested",
  account_deleted: "Account deleted",
  memory_bulk_edit: "Memory notes deleted",
  export_requested: "Export requested",
  export_downloaded: "Export downloaded",
  memory_reset: "Memory reset",
  byo_key_saved: "LLM key saved",
  byo_key_first_used: "LLM key first used",
  byo_key_deleted: "LLM key deleted",
  breaker_limit_set: "Usage limit changed",
}));

const RESULT_TEXT = new Map<string, string>([
  ["success", "Succeeded"],
  ["failure", "Failed"],
]);

const DATE = new Intl.DateTimeFormat("en", { dateStyle: "medium", timeStyle: "short" });

/** "Export requested" for "export_requested"; "Other event" for a name this map does not know. */
export function eventText(event: string): string {
  return EVENT_TEXT.get(event) ?? "Other event";
}

/** "Succeeded" or "Failed"; anything else reads "Other result". */
export function resultText(result: string): string {
  return RESULT_TEXT.get(result) ?? "Other result";
}

/** The local date and time of an entry, as the sessions page writes times. */
export function timeText(occurredAt: string): string {
  const when = new Date(occurredAt);
  return Number.isNaN(when.getTime()) ? "Unknown time" : DATE.format(when);
}
