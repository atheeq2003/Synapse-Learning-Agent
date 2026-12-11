import { type Browser, expect, type Page, test } from "@playwright/test";

const PASSWORD = "correct horse battery staple";

function newEmail(): string {
  return `e2e-${Date.now()}-${Math.floor(Math.random() * 1e6)}@example.test`;
}

async function signUp(page: Page, email: string) {
  await page.goto("/sign-up");
  await page.getByLabel("Email").fill(email);
  await page.getByLabel("Password").fill(PASSWORD);
  await page.getByRole("button", { name: "Create account" }).click();
  await expect(page.getByRole("status")).toHaveText("Account created. Sign in.");
}

async function signIn(page: Page, email: string) {
  await page.goto("/sign-in");
  await page.getByLabel("Email").fill(email);
  await page.getByLabel("Password").fill(PASSWORD);
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByRole("heading", { name: /^(Dashboard|What do you want to learn\?)$/ })).toBeVisible();
}

/** One account signed in on two devices (two contexts share no cookies). */
async function twoDevices(browser: Browser) {
  const email = newEmail();
  const first = await browser.newContext();
  const second = await browser.newContext();
  const here = await first.newPage();
  const there = await second.newPage();
  await signUp(here, email);
  await signIn(here, email);
  await signIn(there, email);
  return { here, there, close: () => Promise.all([first.close(), second.close()]) };
}

test("the sessions page sends a signed-out visitor to sign-in", async ({ page }) => {
  await page.goto("/settings/sessions");
  await expect(page.getByRole("heading", { name: "Sign in" })).toBeVisible();
});

test("a session another device already ended just disappears from the list", async ({
  browser,
}) => {
  const { here, there, close } = await twoDevices(browser);

  await here.goto("/settings/sessions");
  const rows = here.getByRole("listitem").filter({ hasText: " on " });
  await expect(rows).toHaveCount(2);

  // The other device signs itself out while this page still lists it.
  await there.getByRole("button", { name: "Account" }).first().click();
  await there.getByRole("menuitem", { name: "Sign out" }).click();
  await expect(there.getByRole("link", { name: "Create an account" })).toBeVisible();

  // Revoking the stale row is a 404 from the API, shown as success: no error, row removed.
  await here.getByRole("button", { name: /^Sign out / }).click();
  await expect(rows).toHaveCount(1);
  await expect(here.getByText("That session is already gone.")).toHaveCount(0);

  await close();
});

test("a failed first load offers Try again and recovers", async ({ page }) => {
  const email = newEmail();
  await signUp(page, email);
  await signIn(page, email);

  // Fail every list request, as a dead network would, until the block is lifted.
  let blocked = true;
  await page.route("**/v1/sessions", async (route) => {
    if (blocked) await route.abort("connectionrefused");
    else await route.fallback();
  });

  await page.goto("/settings/sessions");
  const problem = page.getByText("Can't reach Synapse");
  await expect(problem).toBeVisible();
  await expect(page.getByText("Loading sessions…")).toHaveCount(0);

  blocked = false;
  await page.getByRole("button", { name: "Try again" }).click();
  await expect(page.getByText("This device")).toBeVisible();
  await expect(problem).toHaveCount(0);
});
