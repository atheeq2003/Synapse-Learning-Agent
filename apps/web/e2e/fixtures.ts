import { expect, test as base, type Page, type Route } from "@playwright/test";

// A Playwright `test` for specs that fake the whole API. Every `/v1` call a page can make has a
// safe default here, a spec can override any route, and a `/v1` request nobody stubbed fails the
// test when it ends (see e2e/README.md).

export { expect };

const API_PATH = /\/v1\//;

export const ME = {
  id: "00000000-0000-7000-8000-000000000001",
  email: "dana@example.test",
  email_confirmed: true,
  created_at: "2026-12-01T10:00:00Z",
  is_demo: false,
};
export const INSTANCE = {
  mode: "self_host",
  oauth_providers: [],
  flags: {
    agents: true,
    billing: false,
    budgets: false,
    byo_keys: false,
    demo: false,
    email: false,
    push: false,
    reminders: false,
    require_email_confirmation: false,
  },
};
export const STATUS = { breaker_open: false, resets_at: null };
export const USAGE = { used_micro_usd: 0, limit_micro_usd: 500_000, resets_on: "2027-01-01" };
export const PROBE_OFFER = { status: "preparing", ready_concepts: 0, probe: null };
export const DEFAULT_THREAD = {
  id: "77777777-7777-4777-8777-777777777777",
  concept_id: "33333333-3333-4333-8333-333333333333",
  messages: [
    {
      id: "88888888-8888-4888-8888-888888888888",
      role: "assistant",
      content: "Hello",
      status: "complete",
      error_code: null,
      created_at: "2026-12-05T10:00:00Z",
    },
  ],
};
const DEFAULT_STREAM = [
  "retry: 100",
  "",
  "id: 1-0",
  "event: map.node",
  `data: ${JSON.stringify({ v: 1, type: "map.node", ref: "root", name: "Topic", description: "A topic", depth: 0 })}`,
  "",
  "id: 2-0",
  "event: map.done",
  `data: ${JSON.stringify({ v: 1, type: "map.done", base_map_id: "22222222-2222-4222-8222-222222222222", nodes: 1, edges: 0, dropped_edges: [] })}`,
  "",
  "",
].join("\n");

/** The headers a cross-origin page needs on every answer, and on the preflight before a POST. */
export function cors(route: Route, extra: Record<string, string> = {}): Record<string, string> {
  return {
    "access-control-allow-origin": route.request().headers().origin ?? "*",
    "access-control-allow-credentials": "true",
    "access-control-allow-headers": "content-type, x-synapse-csrf, last-event-id",
    "access-control-allow-methods": "GET, POST, PUT, PATCH, DELETE, OPTIONS",
    "access-control-expose-headers": "Retry-After, X-Request-ID",
    ...extra,
  };
}

export type Handler = (route: Route) => Promise<void> | void;

export type Api = {
  /** Override a route. `path` is relative to `/v1`, for example `/topics/*\/probe`; it may use `*`. */
  route(path: string, handler: Handler): Promise<void>;
  /** Override a route with a JSON answer. */
  json(path: string, body: unknown, status?: number): Promise<void>;
  /** The `/v1` requests nobody stubbed, as "METHOD path". The test fails if any remain. */
  readonly unstubbed: readonly string[];
};

const GET_DEFAULTS: [string, unknown][] = [
  ["/me", ME],
  ["/instance", INSTANCE],
  ["/status", STATUS],
  ["/usage", USAGE],
  ["/topics", { items: [] }],
  ["/sessions", { items: [], next_cursor: null }],
  ["/memory*", { items: [], next_cursor: null }],
  ["/topics/*/probe", PROBE_OFFER],
  ["/llm-keys", []],
  ["/reviews/summary", { due: 0, next_due_at: null }],
  ["/concepts/*/refresh-offer", { offer: null }],
  [
    "/dashboard",
    {
      due_reviews: 0,
      next_review_at: null,
      next_steps: [],
      topics: [],
      graph: [],
      pending_grades: [],
      guided: [],
    },
  ],
  ["/streak*", { days: 0 }],
  ["/plans/current", null],
  // The ask box is hidden unless a spec says the learner may start runs.
  [
    "/agent/allowance",
    { available: false, runs_left: 10, max_runs: 10, resets_at: "2027-01-01T00:00:00Z" },
  ],
  ["/reminders", { enabled: true, hour: 8, timezone: "UTC" }],
];

async function install(page: Page, unstubbed: string[]): Promise<Api> {
  // Registered first, so it has the lowest priority: Playwright tries the newest route first.
  await page.route(API_PATH, async (route) => {
    const request = route.request();
    if (request.method() === "OPTIONS") {
      return route.fulfill({ status: 204, headers: cors(route) });
    }
    const where = `${request.method()} ${new URL(request.url()).pathname}`;
    unstubbed.push(where);
    return route.fulfill({
      status: 599,
      contentType: "application/problem+json",
      headers: cors(route),
      body: JSON.stringify({ code: "unstubbed", title: `Unstubbed: ${where}`, status: 599 }),
    });
  });

  const api: Api = {
    route: async (path, handler) => {
      await page.route(`**/v1${path}`, handler);
    },
    json: (path, body, status = 200) =>
      api.route(path, (route) => route.fulfill({ status, json: body, headers: cors(route) })),
    unstubbed,
  };

  for (const [path, body] of GET_DEFAULTS) {
    await api.route(path, (route) =>
      route.request().method() === "GET"
        ? route.fulfill({ json: body, headers: cors(route) })
        : route.fallback(),
    );
  }
  await api.route("/concepts/*/thread", (route) =>
    route.request().method() === "POST"
      ? route.fulfill({ json: DEFAULT_THREAD, headers: cors(route) })
      : route.fallback(),
  );
  await api.route("/threads/*", (route) =>
    route.request().method() === "GET"
      ? route.fulfill({ json: { ...DEFAULT_THREAD, messages: [] }, headers: cors(route) })
      : route.fallback(),
  );
  await api.route("/topics/*/map/stream", (route) =>
    route.fulfill({
      status: 200,
      contentType: "text/event-stream",
      headers: cors(route, { "cache-control": "no-cache" }),
      body: DEFAULT_STREAM,
    }),
  );
  return api;
}

/** `test` with the API stubbed. The `api` fixture is on for every test that uses it. */
export const test = base.extend<{ api: Api }>({
  api: [
    async ({ page }, use) => {
      const unstubbed: string[] = [];
      const api = await install(page, unstubbed);
      await use(api);
      expect(unstubbed, "these /v1 requests were not stubbed").toEqual([]);
    },
    { auto: true },
  ],
});
