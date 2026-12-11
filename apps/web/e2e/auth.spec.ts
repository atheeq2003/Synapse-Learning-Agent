import { expect, test } from "@playwright/test";

const PASSWORD = "correct horse battery staple";

function newEmail(): string {
  return `e2e-${Date.now()}-${Math.floor(Math.random() * 1e6)}@example.test`;
}

test("a visitor signs up, signs in and signs out", async ({ page }) => {
  const email = newEmail();

  await page.goto("/");
  await expect(page.getByRole("heading", { level: 1, name: "Synapse" })).toBeVisible();
  await page.getByRole("link", { name: "Create an account" }).click();

  // Sign up. With email off, accounts count as confirmed, so there is no confirm step.
  await expect(page.getByRole("heading", { name: "Create your account" })).toBeVisible();
  await page.getByLabel("Email").fill(email);
  await page.getByLabel("Password").fill(PASSWORD);
  await page.getByRole("button", { name: "Create account" }).click();

  // Sign in.
  await expect(page.getByRole("status")).toHaveText("Account created. Sign in.");
  await page.getByLabel("Email").fill(email);
  await page.getByLabel("Password").fill(PASSWORD);
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByRole("heading", { name: /^(Dashboard|What do you want to learn\?)$/ })).toBeVisible();
  await expect(page.getByRole("navigation", { name: "Main" })).toBeVisible();

  // The session survives a reload.
  await page.reload();
  await expect(page.getByRole("heading", { name: /^(Dashboard|What do you want to learn\?)$/ })).toBeVisible();

  // Sign out (the CSRF header is needed for this call).
  await page.getByRole("button", { name: "Account" }).first().click();
  await page.getByRole("menuitem", { name: "Sign out" }).click();
  await expect(page.getByRole("link", { name: "Create an account" })).toBeVisible();

  await page.reload();
  await expect(page.getByRole("heading", { level: 1, name: "Synapse" })).toBeVisible();
});

test("a wrong password shows one generic message", async ({ page }) => {
  await page.goto("/sign-in");
  await page.getByLabel("Email").fill(newEmail());
  await page.getByLabel("Password").fill("not the password");
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByText("Email or password is wrong.")).toBeVisible();
});

test("the sign-in page shows no provider buttons when none are on", async ({ page }) => {
  await page.goto("/sign-in");
  await expect(page.getByRole("button", { name: "Sign in" })).toBeVisible();
  await expect(page.getByRole("link", { name: /Continue with/ })).toHaveCount(0);
});

test("a visitor asks for a password reset link from the sign-in page", async ({ page }) => {
  await page.goto("/sign-in");
  await page.getByRole("link", { name: "Forgot your password?" }).click();
  await expect(page.getByRole("heading", { name: "Reset your password" })).toBeVisible();

  // The answer is the same for an address with no account.
  await page.getByLabel("Email").fill(newEmail());
  await page.getByRole("button", { name: "Send link" }).click();
  await expect(page.getByRole("status")).toHaveText(
    "If that address has an account, a reset link is on its way.",
  );

  await page.getByRole("link", { name: "Back to sign in" }).click();
  await expect(page.getByRole("heading", { name: "Sign in" })).toBeVisible();
});

test("a reset link that does not work is explained and a new one can be asked for", async ({
  page,
}) => {
  await page.goto("/reset-password?token=not-a-real-token");
  await expect(page.getByRole("heading", { name: "Choose a new password" })).toBeVisible();
  // The single-use token leaves the address bar at once.
  await expect(page).toHaveURL(/\/reset-password$/);

  await page.getByLabel("New password").fill("a brand new password");
  await page.getByRole("button", { name: "Set password" }).click();
  await expect(page.getByText("This link doesn't work. Ask for a new one.")).toBeVisible();
  await expect(page.getByRole("button", { name: "Send link" })).toBeVisible();
});

test("a reset link that works sets the password and returns to sign-in", async ({ page }) => {
  // With email off no real token exists, so the confirm call is answered here.
  await page.route("**/v1/auth/password-reset/confirm", (route) =>
    route.fulfill({ status: 204, body: "" }),
  );
  await page.goto("/reset-password?token=stubbed-token");
  await page.getByLabel("New password").fill("a brand new password");
  await page.getByRole("button", { name: "Set password" }).click();

  await expect(page).toHaveURL(/\/sign-in\?reset=1$/);
  await expect(page.getByRole("status")).toHaveText("Password changed. Sign in with the new one.");
});

test("asking for a new link replaces the 'link doesn't work' notice", async ({ page }) => {
  await page.goto("/reset-password?token=not-a-real-token");
  await page.getByLabel("New password").fill("a brand new password");
  await page.getByRole("button", { name: "Set password" }).click();
  await expect(page.getByText("This link doesn't work. Ask for a new one.")).toBeVisible();

  await page.getByLabel("Email").fill(newEmail());
  await page.getByRole("button", { name: "Send link" }).click();
  await expect(page.getByRole("status")).toHaveText(
    "If that address has an account, a reset link is on its way.",
  );
  await expect(page.getByText("This link doesn't work. Ask for a new one.")).toHaveCount(0);
});

// The API sends a browser here when it refuses a provider sign-in (its integration tests check
// the exact redirect), so this is the page the person lands on.
test("a refused provider sign-in explains the linking rule", async ({ page }) => {
  await page.goto("/sign-in?error=oauth_email_in_use");
  await expect(page.getByRole("status")).toHaveText(
    "An account with this email exists. Sign in with your existing method to link this provider.",
  );
  await expect(page.getByRole("button", { name: "Sign in" })).toBeVisible();
});

test("the theme choice is kept before sign-in", async ({ page }) => {
  await page.goto("/sign-in");
  await page.evaluate(() => window.localStorage.setItem("synapse-theme", "dark"));
  await page.reload();
  await expect(page.locator("html")).toHaveClass(/dark/);
});

test("a visitor picks a theme from the toggle and it survives a reload", async ({ page }) => {
  await page.goto("/sign-in");

  await page.getByRole("button", { name: /^Theme:/ }).click();
  await page.getByRole("menuitemradio", { name: "Dark" }).click();
  await expect(page.locator("html")).toHaveClass(/dark/);
  await expect(page.getByRole("button", { name: "Theme: Dark" })).toBeVisible();

  await page.reload();
  await expect(page.locator("html")).toHaveClass(/dark/);

  await page.getByRole("button", { name: "Theme: Dark" }).click();
  await page.getByRole("menuitemradio", { name: "Light" }).click();
  await expect(page.locator("html")).not.toHaveClass(/dark/);
});

test("the System theme follows the operating system", async ({ page }) => {
  await page.emulateMedia({ colorScheme: "dark" });
  await page.goto("/sign-in");
  await page.getByRole("button", { name: /^Theme:/ }).click();
  await page.getByRole("menuitemradio", { name: "System" }).click();
  await expect(page.locator("html")).toHaveClass(/dark/);

  await page.emulateMedia({ colorScheme: "light" });
  await expect(page.locator("html")).not.toHaveClass(/dark/);
});

test("revoking a session from the sessions page signs that device out", async ({ browser }) => {
  const email = newEmail();
  const first = await browser.newContext();
  const second = await browser.newContext();
  const here = await first.newPage();
  const there = await second.newPage();

  // One account, two devices (two browser contexts share no cookies).
  await here.goto("/sign-up");
  await here.getByLabel("Email").fill(email);
  await here.getByLabel("Password").fill(PASSWORD);
  await here.getByRole("button", { name: "Create account" }).click();
  await expect(here.getByRole("status")).toHaveText("Account created. Sign in.");
  for (const page of [here, there]) {
    await page.goto("/sign-in");
    await page.getByLabel("Email").fill(email);
    await page.getByLabel("Password").fill(PASSWORD);
    await page.getByRole("button", { name: "Sign in" }).click();
    await expect(page.getByRole("heading", { name: /^(Dashboard|What do you want to learn\?)$/ })).toBeVisible();
  }

  // The first device sees both sessions and cannot revoke its own row.
  await here.goto("/settings/sessions");
  await expect(here.getByRole("heading", { name: "Sessions" })).toBeVisible();
  const rows = here.getByRole("listitem").filter({ hasText: " on " });
  await expect(rows).toHaveCount(2);
  await expect(here.getByText("This device")).toHaveCount(1);
  await expect(here.getByRole("button", { name: /^Sign out / })).toHaveCount(1);

  // Revoking the other one removes its row.
  await here.getByRole("button", { name: /^Sign out / }).click();
  await expect(rows).toHaveCount(1);

  // The other device is sent to sign-in on its next call to a signed-in page.
  await there.goto("/settings/sessions");
  await expect(there.getByRole("heading", { name: "Sign in" })).toBeVisible();

  // This device is still signed in.
  await here.reload();
  await expect(here.getByRole("heading", { name: "Sessions" })).toBeVisible();

  await first.close();
  await second.close();
});
