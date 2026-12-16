import { type Api, cors, expect, INSTANCE, ME, test } from "./fixtures";

// The demo account as a visitor sees it. The API is stubbed (see ./fixtures): `/me` answers 401
// until the visit starts, then the demo account, which is read only.

const DEMO_ME = { ...ME, email: "demo@synapse.invalid", is_demo: true };
const DEMO_INSTANCE = { ...INSTANCE, flags: { ...INSTANCE.flags, demo: true } };
const SIGNED_OUT = { code: "not_authenticated", title: "Sign in to continue.", status: 401 };
const TOPIC = "11111111-1111-4111-8111-111111111111";
const CONCEPT = "33333333-3333-4333-8333-333333333333";
const RNN = "44444444-4444-4444-8444-444444444444";
// One topic, so the dashboard is not the first-visit screen and the ask box is on it.
const DASHBOARD_WITH_TOPIC = {
  due_reviews: 0,
  next_review_at: null,
  next_steps: [],
  topics: [
    {
      topic_id: TOPIC,
      concept_id: CONCEPT,
      name: "Transformers",
      created_at: "2026-12-05T10:00:00Z",
      map_ready: true,
      counts: { learned: 0, fading: 0, learning: 0, unknown: 1, total: 1 },
    },
  ],
  graph: [],
  pending_grades: [],
  guided: [],
};

/** The same dashboard with the demo's two guided cards, as the API sends them to the demo account. */
const DASHBOARD_WITH_TOUR = {
  ...DASHBOARD_WITH_TOPIC,
  guided: [
    {
      kind: "refresh",
      topic_id: TOPIC,
      concept_id: CONCEPT,
      concept_name: "Transformers",
    },
    { kind: "relate", topic_id: TOPIC, concept_id: RNN, concept_name: "RNN" },
  ],
};

/** A visitor: signed out until `POST /v1/auth/demo`, then signed in to the demo account. */
async function stubVisit(api: Api, dashboard: unknown = null) {
  let visiting = false;
  await api.route("/me", (route) => {
    if (route.request().method() !== "GET") return route.fallback();
    return visiting
      ? route.fulfill({ json: DEMO_ME, headers: cors(route) })
      : route.fulfill({
          status: 401,
          contentType: "application/problem+json",
          headers: cors(route),
          body: JSON.stringify(SIGNED_OUT),
        });
  });
  await api.route("/auth/demo", (route) => {
    visiting = true;
    return route.fulfill({ json: DEMO_ME, headers: cors(route) });
  });
  if (dashboard !== null) await api.json("/dashboard", dashboard);
}

test("a visitor opens the demo from the landing page and sees a read-only dashboard", async ({
  page,
  api,
}) => {
  await api.json("/instance", DEMO_INSTANCE);
  await stubVisit(api);

  await page.goto("/");
  await page.getByRole("button", { name: "Try the demo" }).click();

  const banner = page
    .getByRole("status")
    .filter({ hasText: "You're viewing a demo learner's history. Read-only." });
  await expect(banner).toBeVisible();
  await expect(banner.getByRole("link", { name: "Sign up" })).toHaveAttribute("href", "/sign-up");
  await expect(banner.getByRole("button", { name: "Dismiss" })).toHaveCount(0);

  const newTopic = page.getByRole("button", { name: "New topic", exact: true });
  await expect(newTopic).toBeDisabled();
  await expect(newTopic).toHaveAttribute("title", "Read-only demo. Sign up to learn your own topics.");
});

test("a visitor sees the ask box, disabled with the tooltip", async ({ page, api }) => {
  await api.json("/instance", DEMO_INSTANCE);
  await stubVisit(api, DASHBOARD_WITH_TOPIC);

  await page.goto("/");
  await page.getByRole("button", { name: "Try the demo" }).click();
  await expect(page.getByRole("heading", { name: "Ask Synapse" })).toBeVisible();
  const ask = page.getByRole("button", { name: "Ask", exact: true });
  await expect(ask).toBeDisabled();
  await expect(ask).toHaveAttribute("title", "Read-only demo. Sign up to learn your own topics.");
});

test("the landing page has no demo button when the instance does not offer the demo", async ({
  page,
  api,
}) => {
  await stubVisit(api);

  await page.goto("/");
  await expect(page.getByRole("link", { name: "Sign in" })).toBeVisible();
  await expect(page.getByRole("button", { name: "Try the demo" })).toHaveCount(0);
});

test("a visitor sees the two guided cards, each opening its concept on the map", async ({
  page,
  api,
}) => {
  await api.json("/instance", DEMO_INSTANCE);
  await stubVisit(api, DASHBOARD_WITH_TOUR);

  await page.goto("/");
  await page.getByRole("button", { name: "Try the demo" }).click();
  const refresh = page.getByRole("link", {
    name: "See a weak-prerequisite refresh (Transformers)",
  });
  const relate = page.getByRole("link", {
    name: "See a relate explanation (RNN → earlier thread)",
  });
  await expect(refresh).toHaveAttribute("href", `/topics/${TOPIC}?concept=${CONCEPT}`);
  await expect(relate).toHaveAttribute("href", `/topics/${TOPIC}?concept=${RNN}`);
});
