import { expect, type Page, test } from "@playwright/test";

const PASSWORD = "correct horse battery staple";

async function signedIn(page: Page) {
  const email = `e2e-${Date.now()}-${Math.floor(Math.random() * 1e6)}@example.test`;
  await page.goto("/sign-up");
  await page.getByLabel("Email").fill(email);
  await page.getByLabel("Password").fill(PASSWORD);
  await page.getByRole("button", { name: "Create account" }).click();
  await expect(page.getByRole("status")).toHaveText(
    "Account created. Sign in.",
  );
  await page.goto("/sign-in");
  await page.getByLabel("Email").fill(email);
  await page.getByLabel("Password").fill(PASSWORD);
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByRole("heading", { name: "Dashboard" })).toBeVisible();
}

const SENSES = {
  topic_id: "11111111-1111-4111-8111-111111111111",
  status: "needs_sense",
  concept_id: null,
  name: null,
  map_status: null,
  senses: [
    {
      index: 0,
      name: "Transformer (neural network)",
      description: "Attention models",
    },
    {
      index: 1,
      name: "Transformer (electrical device)",
      description: "Power equipment",
    },
  ],
};
const RESOLVED = {
  ...SENSES,
  status: "resolved",
  concept_id: "22222222-2222-4222-8222-222222222222",
  name: "Transformer (neural network)",
  senses: [],
  map_status: "started",
};

/** The API's answers are stubbed: the page's behaviour is under test, not the model. */
async function stubTopics(page: Page, calibrations: unknown[]) {
  await page.route("**/v1/topics", (route) => route.fulfill({ json: SENSES }));
  await page.route("**/v1/topics/*/sense", (route) =>
    route.fulfill({ json: RESOLVED }),
  );
  await page.route("**/v1/topics/*/calibration", (route) => {
    calibrations.push(route.request().postDataJSON());
    return route.fulfill({
      json: { topic_id: SENSES.topic_id, shown_depth: 2, skipped: false },
    });
  });
}

test("N opens the dialog; type, pick a meaning, calibrate, and the map opens", async ({
  page,
}) => {
  await signedIn(page);
  const calibrations: unknown[] = [];
  await stubTopics(page, calibrations);

  await page.keyboard.press("n");
  const dialog = page.getByRole("dialog", { name: "New topic" });
  await expect(dialog).toBeVisible();
  await dialog.getByLabel("Topic").fill("transformers");
  await dialog.getByLabel("Topic").press("Enter");

  await dialog.getByRole("radio", { name: /electrical device/ }).check();
  await dialog.getByRole("button", { name: "Continue" }).click();

  await expect(dialog.getByText("Question 1 of 3")).toBeVisible();
  await dialog.getByRole("radio", { name: "A quick overview" }).check();
  await dialog.getByRole("button", { name: "Next" }).click();
  await dialog.getByRole("radio", { name: "A little" }).check();
  await dialog.getByRole("button", { name: "Next" }).click();
  await dialog.getByRole("radio", { name: "A balanced map" }).check();
  await dialog.getByRole("button", { name: "Finish" }).click();

  await expect(page).toHaveURL(new RegExp(`/topics/${SENSES.topic_id}$`));
  expect(calibrations).toEqual([
    { answers: { goal: "overview", background: "some", depth: "balanced" } },
  ]);
});

test("Skip saves no answers and opens the map", async ({ page }) => {
  await signedIn(page);
  const calibrations: unknown[] = [];
  await stubTopics(page, calibrations);
  await page.route("**/v1/topics", (route) =>
    route.fulfill({ json: RESOLVED }),
  );

  await page.getByRole("button", { name: "New topic" }).first().click();
  const dialog = page.getByRole("dialog", { name: "New topic" });
  await dialog.getByLabel("Topic").fill("transformers");
  await dialog.getByLabel("Topic").press("Enter");
  await dialog.getByRole("button", { name: "Skip" }).click();

  await expect(page).toHaveURL(new RegExp(`/topics/${SENSES.topic_id}$`));
  expect(calibrations).toEqual([{ answers: {} }]);
});

test("a refused topic shows the policy link and no retry", async ({ page }) => {
  await signedIn(page);
  await page.route("**/v1/topics", (route) =>
    route.fulfill({
      status: 422,
      contentType: "application/problem+json",
      json: {
        code: "topic_refused",
        status: 422,
        title: "t",
        detail: "d",
        type: "x",
        request_id: "r",
      },
    }),
  );
  await page.getByRole("button", { name: "New topic" }).first().click();
  const dialog = page.getByRole("dialog", { name: "New topic" });
  await dialog.getByLabel("Topic").fill("something");
  await dialog.getByLabel("Topic").press("Enter");
  await expect(
    dialog.getByText("Synapse can't build a map for this topic."),
  ).toBeVisible();
  await expect(
    dialog.getByRole("link", { name: "Read the content policy" }),
  ).toBeVisible();
  await expect(
    dialog.getByRole("button", { name: /retry|try again/i }),
  ).toHaveCount(0);
});

test("Escape closes the dialog without creating a topic", async ({ page }) => {
  await signedIn(page);
  let created = 0;
  await page.route("**/v1/topics", (route) => {
    created += 1;
    return route.fulfill({ json: SENSES });
  });

  await page.keyboard.press("n");
  const dialog = page.getByRole("dialog", { name: "New topic" });
  await expect(dialog).toBeVisible();
  await page.keyboard.press("Escape");

  await expect(dialog).toBeHidden();
  await expect(page.getByRole("heading", { name: "Dashboard" })).toBeVisible();
  expect(created).toBe(0);
});
