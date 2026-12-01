// Hand-written entry point. `schema.ts` and `openapi.json` are generated: never edit them.
import createClient, { type Client } from "openapi-fetch";

import type { components, paths } from "./schema";

export type { components, paths } from "./schema";

/** Every API error: RFC 9457 problem+json. Branch on `code`, never on `detail` or `title`. */
export type Problem = components["schemas"]["Problem"];

export type ApiClient = Client<paths>;

/** A typed client for the `/v1` API. Sends cookies, so sessions work across origins. */
export function createApiClient(baseUrl: string): ApiClient {
  return createClient<paths>({ baseUrl, credentials: "include" });
}
