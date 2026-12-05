import AxeBuilder from "@axe-core/playwright";
import { expect, type Page, test } from "@playwright/test";

// Every API call the page makes is stubbed, so no account is touched and nothing is deleted.
const ME = {
  id: "00000000-0000-7000-8000-000000000001",
  email: "dana@example.test",
  email_confirmed: true,
  created_at: "2026-12-01T10:00:00Z",
};
const INSTANCE = {
  mode: "self_host",
  oauth_providers: [],
  flags: {
    budgets: false,
    demo: false,
    byo_keys: false,
    email: false,
    require_email_confirmation: false,
    reminders: false,
    push: false,
    billing: false,
  },
};
const STATUS = { breaker_open: false, resets_at: "2026-12-06T00:00:00Z" };
const MESSAGE = "Your account is being deleted. This finishes within 24 hours.";

type Calls = { deletions: unknown[] };

/** Stub everything the settings page and the landing page ask the API for. */
async function stubApi(
  page: Page,
  deletion: "ok" | "down" | "error" = "ok",
): Promise<Calls> {
  const calls: Calls = { deletions: [] };
  let deleted = false;
  await page.route("**/v1/instance", (route) =>
    route.fulfill({ json: INSTANCE }),
  );
  await page.route("**/v1/status", (route) => route.fulfill({ json: STATUS }));
  await page.route("**/v1/me", (route) =>
    deleted
      ? route.fulfill({
          status: 401,
          contentType: "application/problem+json",
          json: {
            type: "about:blank",
            title: "Unauthorized",
            status: 401,
            code: "not_authenticated",
          },
        })
      : route.fulfill({ json: ME }),
  );
  await page.route("**/v1/me/deletion", async (route) => {
    calls.deletions.push(route.request().postDataJSON());
    if (deletion === "down") return route.abort("connectionrefused");
    if (deletion === "error")
      return route.fulfill({
        status: 500,
        contentType: "application/problem+json",
        json: { type: "about:blank", title: "Server Error", status: 500 },
      });
    deleted = true;
    return route.fulfill({ status: 202, json: { status: "deleting" } });
  });
  return calls;
}

test("typing delete enables the button and the learner lands on the landing page", async ({
  page,
}) => {
  const calls = await stubApi(page);
  await page.goto("/settings/delete-account");
  await page.getByRole("button", { name: "Delete account" }).click();

  const dialog = page.getByRole("dialog");
  await expect(dialog).toContainText("within 24 hours");
  const confirm = dialog.getByRole("button", { name: "Delete my account" });
  await expect(confirm).toBeDisabled();
  await dialog.getByLabel(/Type/).fill("delet");
  await expect(confirm).toBeDisabled();
  await dialog.getByLabel(/Type/).fill("delete");
  await expect(confirm).toBeEnabled();
  await confirm.click();

  await expect(page).toHaveURL(/\/\?reason=account_deleting$/);
  await expect(page.getByRole("status")).toHaveText(MESSAGE);
  await expect(
    page.getByRole("link", { name: "Create an account" }),
  ).toBeVisible();
  expect(calls.deletions).toEqual([{ confirm: "delete" }]);
});

test("cancel closes the dialog and sends nothing", async ({ page }) => {
  const calls = await stubApi(page);
  await page.goto("/settings/delete-account");
  await page.getByRole("button", { name: "Delete account" }).click();
  await page.getByRole("dialog").getByLabel(/Type/).fill("delete");
  await page.getByRole("button", { name: "Cancel" }).click();
  await expect(page.getByRole("dialog")).toHaveCount(0);
  await expect(
    page.getByRole("heading", { name: "Delete account" }),
  ).toBeVisible();
  expect(calls.deletions).toEqual([]);
});

test("a failed request keeps the dialog open with an error", async ({
  page,
}) => {
  const calls = await stubApi(page, "down");
  await page.goto("/settings/delete-account");
  await page.getByRole("button", { name: "Delete account" }).click();
  const dialog = page.getByRole("dialog");
  await dialog.getByLabel(/Type/).fill("delete");
  await dialog.getByRole("button", { name: "Delete my account" }).click();
  await expect(dialog.getByRole("alert")).toContainText("Can't reach Synapse");
  await expect(page).toHaveURL(/\/settings\/delete-account$/);
  expect(calls.deletions).toHaveLength(1);
});

test("the settings list links to the page", async ({ page }) => {
  await stubApi(page);
  await page.goto("/settings");
  await page.getByRole("link", { name: "Delete account" }).click();
  await expect(page).toHaveURL(/\/settings\/delete-account$/);
});

test("signing in during the window shows the same message", async ({
  page,
}) => {
  await page.route("**/v1/instance", (route) =>
    route.fulfill({ json: INSTANCE }),
  );
  await page.route("**/v1/auth/sign-in", (route) =>
    route.fulfill({
      status: 409,
      contentType: "application/problem+json",
      json: {
        type: "about:blank",
        title: "Conflict",
        status: 409,
        code: "account_deleting",
        detail: MESSAGE,
      },
    }),
  );
  await page.goto("/sign-in");
  await page.getByLabel("Email").fill("dana@example.test");
  await page.getByLabel("Password").fill("correct horse battery staple");
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByText(MESSAGE)).toBeVisible();
  await expect(page).toHaveURL(/\/sign-in$/);
});

async function openDialog(page: Page) {
  await page.goto("/settings/delete-account");
  const opener = page.getByRole("button", { name: "Delete account" });
  await opener.click();
  const dialog = page.getByRole("dialog");
  await expect(dialog).toBeVisible();
  return { opener, dialog };
}

test("the settings page shows the section and the button opens the confirm dialog", async ({
  page,
}) => {
  await stubApi(page);
  await page.goto("/settings/delete-account");
  await expect(
    page.getByRole("heading", { name: "Delete account" }),
  ).toBeVisible();
  await expect(page.getByRole("dialog")).toHaveCount(0);
  await page.getByRole("button", { name: "Delete account" }).click();
  await expect(
    page.getByRole("dialog", { name: "Delete your account?" }),
  ).toBeVisible();
});

test("the confirm button stays disabled for wrong text", async ({ page }) => {
  const calls = await stubApi(page);
  const { dialog } = await openDialog(page);
  const confirm = dialog.getByRole("button", { name: "Delete my account" });
  const field = dialog.getByLabel(/Type/);
  for (const wrong of ["", "d", "delet", "deletes", "delete it", "remove"]) {
    await field.fill(wrong);
    await expect(confirm).toBeDisabled();
  }
  await field.fill("delete");
  await expect(confirm).toBeEnabled();
  await field.fill("delete!");
  await expect(confirm).toBeDisabled();
  expect(calls.deletions).toEqual([]);
});

test("keyboard only: type, Tab to the button and press Enter", async ({
  page,
}) => {
  const calls = await stubApi(page);
  const { dialog } = await openDialog(page);
  // Focus moves into the dialog on its own; the field is the first control.
  await expect(dialog.getByLabel(/Type/)).toBeFocused();
  await page.keyboard.type("delete");
  await page.keyboard.press("Tab"); // Cancel
  await page.keyboard.press("Tab"); // Delete my account
  await expect(
    dialog.getByRole("button", { name: "Delete my account" }),
  ).toBeFocused();
  await page.keyboard.press("Enter");
  await expect(page).toHaveURL(/\/\?reason=account_deleting$/);
  await expect(page.getByRole("status")).toHaveText(MESSAGE);
  expect(calls.deletions).toEqual([{ confirm: "delete" }]);
});

test("Enter in the field does nothing until the word is right", async ({
  page,
}) => {
  const calls = await stubApi(page);
  const { dialog } = await openDialog(page);
  await dialog.getByLabel(/Type/).fill("nope");
  await page.keyboard.press("Enter");
  await expect(dialog).toBeVisible();
  expect(calls.deletions).toEqual([]);
});

test("Escape closes the dialog, changes nothing and returns focus to the opener", async ({
  page,
}) => {
  const calls = await stubApi(page);
  const { opener, dialog } = await openDialog(page);
  await dialog.getByLabel(/Type/).fill("delete");
  await page.keyboard.press("Escape");
  await expect(page.getByRole("dialog")).toHaveCount(0);
  await expect(opener).toBeFocused();
  await expect(page).toHaveURL(/\/settings\/delete-account$/);
  expect(calls.deletions).toEqual([]);
});

test("Cancel by keyboard returns focus to the opener, and reopening starts empty", async ({
  page,
}) => {
  const calls = await stubApi(page);
  const { opener, dialog } = await openDialog(page);
  await dialog.getByLabel(/Type/).fill("delete");
  await page.keyboard.press("Tab");
  await expect(dialog.getByRole("button", { name: "Cancel" })).toBeFocused();
  await page.keyboard.press("Enter");
  await expect(page.getByRole("dialog")).toHaveCount(0);
  await expect(opener).toBeFocused();
  await opener.click();
  const reopened = page.getByRole("dialog");
  await expect(reopened.getByLabel(/Type/)).toHaveValue("");
  await expect(
    reopened.getByRole("button", { name: "Delete my account" }),
  ).toBeDisabled();
  expect(calls.deletions).toEqual([]);
});

test("a server error shows a message, keeps the dialog usable and the account signed in", async ({
  page,
}) => {
  const calls = await stubApi(page, "error");
  const { dialog } = await openDialog(page);
  await dialog.getByLabel(/Type/).fill("delete");
  const confirm = dialog.getByRole("button", { name: "Delete my account" });
  await confirm.click();
  await expect(dialog.getByRole("alert")).toBeVisible();
  await expect(confirm).toBeEnabled(); // not stuck busy: the learner can retry
  expect(calls.deletions).toHaveLength(1);

  await dialog.getByRole("button", { name: "Cancel" }).click();
  await expect(page.getByRole("dialog")).toHaveCount(0);
  // Still signed in: settings loads instead of redirecting to sign-in.
  await page.goto("/settings");
  await expect(page.getByRole("link", { name: "Sessions" })).toBeVisible();
  await expect(page).toHaveURL(/\/settings$/);
});

test("the open dialog has no axe violations", async ({ page }) => {
  await stubApi(page);
  const { dialog } = await openDialog(page);
  await dialog.getByLabel(/Type/).fill("delete");
  const results = await new AxeBuilder({ page }).analyze();
  expect(results.violations).toEqual([]);
});
