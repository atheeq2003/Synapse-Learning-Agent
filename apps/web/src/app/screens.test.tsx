import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { StrictMode } from "react";
import { beforeEach, describe, expect, test, vi } from "vitest";

import type { Instance, Result } from "@/lib/api";
import { PENDING_EMAIL_KEY } from "@/lib/pending-email";

const nav = vi.hoisted(() => ({ replace: vi.fn(), params: new URLSearchParams(), path: "/" }));
vi.mock("next/navigation", () => ({
  useRouter: () => ({ replace: nav.replace }),
  useSearchParams: () => nav.params,
  usePathname: () => nav.path,
}));

const fake = vi.hoisted(() => ({
  instance: vi.fn(),
  status: vi.fn(),
  reviewSummary: vi.fn(),
  dashboard: vi.fn(),
  streak: vi.fn(),
  currentPlan: vi.fn(),
  // The ask box stays hidden here: the learner may not start runs in these screens.
  agentAllowance: vi.fn(() => new Promise(() => {})),
  me: vi.fn(),
  signIn: vi.fn(),
  signUp: vi.fn(),
  signOut: vi.fn(),
  confirmEmail: vi.fn(),
  resendConfirmation: vi.fn(),
  requestPasswordReset: vi.fn(),
  resetPassword: vi.fn(),
}));
vi.mock("@/lib/api", async (original) => ({
  ...(await original<typeof import("@/lib/api")>()),
  api: () => fake,
}));

import { isActive } from "@/components/app-rail";
import { ConfirmScreen } from "./confirm/confirm-screen";
import { HomeScreen } from "./home-screen";
import { ResetPasswordScreen } from "./reset-password/reset-password-screen";
import { SignInScreen } from "./sign-in/sign-in-screen";
import { SignUpScreen } from "./sign-up/sign-up-screen";

const FLAGS = {
  agents: true,
  budgets: false,
  demo: false,
  byo_keys: false,
  email: false,
  require_email_confirmation: false,
  reminders: false,
  push: false,
  billing: false,
};
const instance = (over: Partial<Instance> = {}, flags: Partial<Instance["flags"]> = {}): Result<Instance> => ({
  ok: true,
  data: { mode: "self_host", oauth_providers: [], flags: { ...FLAGS, ...flags }, ...over },
});
const failure = (code: string, retryAfter: number | null = null, status = 400): Result<never> => ({
  ok: false,
  code,
  retryAfter,
  status,
});
const ME = { id: "1", email: "dana@example.test", email_confirmed: true, created_at: "2026-01-01T00:00:00Z" };

beforeEach(() => {
  vi.resetAllMocks();
  // The app rail asks for the review count on every page.
  fake.reviewSummary.mockResolvedValue({ ok: true, data: { due: 0, next_due_at: null } });
  fake.streak.mockResolvedValue({ ok: true, data: { days: 0 } });
  fake.currentPlan.mockResolvedValue({ ok: true, data: null });
  // The home page has a topic, so it shows the dashboard rather than the first-visit prompt.
  fake.dashboard.mockResolvedValue({
    ok: true,
    data: {
      due_reviews: 0,
      next_review_at: null,
      next_steps: [],
      topics: [
        {
          topic_id: "11111111-1111-4111-8111-111111111111",
          concept_id: "22222222-2222-4222-8222-222222222222",
          name: "Calculus",
          created_at: "2026-12-05T10:00:00Z",
          map_ready: false,
          counts: { learned: 0, fading: 0, learning: 0, unknown: 0, total: 0 },
        },
      ],
      graph: [],
      pending_grades: [],
      guided: [],
    },
  });
  nav.params = new URLSearchParams();
  nav.path = "/";
  fake.instance.mockResolvedValue(instance());
  fake.status.mockResolvedValue({
    ok: true,
    data: { breaker_open: false, resets_at: "2026-12-04T00:00:00Z" },
  });
});

describe("sign in", () => {
  test("shows only the providers the instance has on", async () => {
    fake.instance.mockResolvedValue(instance({ oauth_providers: ["github"] }));
    render(<SignInScreen />);
    expect(await screen.findByRole("link", { name: "Continue with GitHub" })).toHaveAttribute(
      "href",
      expect.stringContaining("/v1/auth/oauth/github/start"),
    );
    expect(screen.queryByRole("link", { name: /Google/ })).toBeNull();
  });

  test("offers the theme toggle before sign-in", async () => {
    render(<SignInScreen />);
    await waitFor(() => expect(fake.instance).toHaveBeenCalled());
    expect(screen.getByRole("button", { name: /^Theme:/ })).toBeInTheDocument();
  });

  test("shows no provider button when none are on", async () => {
    render(<SignInScreen />);
    await waitFor(() => expect(fake.instance).toHaveBeenCalled());
    expect(screen.queryByRole("link", { name: /Continue with/ })).toBeNull();
  });

  test("signs in and goes to the app", async () => {
    fake.signIn.mockResolvedValue({ ok: true, data: ME });
    render(<SignInScreen />);
    await userEvent.type(screen.getByLabelText("Email"), "dana@example.test");
    await userEvent.type(screen.getByLabelText("Password"), "a long password");
    await userEvent.click(screen.getByRole("button", { name: "Sign in" }));
    expect(fake.signIn).toHaveBeenCalledWith("dana@example.test", "a long password");
    await waitFor(() => expect(nav.replace).toHaveBeenCalledWith("/"));
  });

  test("wrong credentials show one generic message", async () => {
    fake.signIn.mockResolvedValue(failure("invalid_credentials", null, 401));
    render(<SignInScreen />);
    await userEvent.type(screen.getByLabelText("Email"), "nobody@example.test");
    await userEvent.type(screen.getByLabelText("Password"), "x");
    await userEvent.click(screen.getByRole("button", { name: "Sign in" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Email or password is wrong.");
    expect(nav.replace).not.toHaveBeenCalled();
  });

  test("an account being deleted shows the deletion message and signs nobody in", async () => {
    fake.signIn.mockResolvedValue(failure("account_deleting", null, 409));
    render(<SignInScreen />);
    await userEvent.type(screen.getByLabelText("Email"), "dana@example.test");
    await userEvent.type(screen.getByLabelText("Password"), "a long password");
    await userEvent.click(screen.getByRole("button", { name: "Sign in" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Your account is being deleted. This finishes within 24 hours.",
    );
    expect(nav.replace).not.toHaveBeenCalled();
  });

  test("a provider sign-in refused for a deleting account shows the same message", async () => {
    nav.params = new URLSearchParams("error=account_deleting");
    render(<SignInScreen />);
    expect(await screen.findByRole("status")).toHaveTextContent(
      "Your account is being deleted. This finishes within 24 hours.",
    );
  });

  test("a rate limit shows the wait and blocks the form until it ends", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      fake.signIn.mockResolvedValue(failure("rate_limited", 2, 429));
      render(<SignInScreen />);
      const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
      await user.type(screen.getByLabelText("Email"), "dana@example.test");
      await user.type(screen.getByLabelText("Password"), "x");
      await user.click(screen.getByRole("button", { name: "Sign in" }));
      expect(await screen.findByRole("alert")).toHaveTextContent("Try again in 2 seconds.");
      expect(screen.getByRole("button", { name: /Sign in \(2\)/ })).toBeDisabled();
      await act(() => vi.advanceTimersByTimeAsync(1000));
      await act(() => vi.advanceTimersByTimeAsync(1000));
      await waitFor(() => expect(screen.getByRole("button", { name: "Sign in" })).toBeEnabled());
    } finally {
      vi.useRealTimers();
    }
  });

  test("a revoked session shows the signed-out message", () => {
    nav.params = new URLSearchParams("reason=signed_out");
    render(<SignInScreen />);
    expect(screen.getByRole("status")).toHaveTextContent("You were signed out from another session.");
  });

  test("an OAuth email already in use shows the linking message", () => {
    nav.params = new URLSearchParams("error=oauth_email_in_use");
    render(<SignInScreen />);
    expect(screen.getByRole("status")).toHaveTextContent(
      "An account with this email exists. Sign in with your existing method to link this provider.",
    );
  });

  test.each([
    ["oauth_failed", "Sign-in with the provider didn't finish. Try again."],
    ["oauth_account_in_use", "That account is linked to another Synapse account."],
  ])("a refused provider sign-in (%s) says why", (code, text) => {
    nav.params = new URLSearchParams(`error=${code}`);
    render(<SignInScreen />);
    expect(screen.getByRole("status")).toHaveTextContent(text);
  });

  test("an unknown error code shows no message", () => {
    nav.params = new URLSearchParams("error=something_else");
    render(<SignInScreen />);
    expect(screen.queryByRole("status")).toBeNull();
  });

  test.each([
    ["created=1", "Account created. Sign in."],
    ["confirmed=1", "Email confirmed. Sign in."],
    ["reset=1", "Password changed. Sign in with the new one."],
  ])("says so after %s", (query, text) => {
    nav.params = new URLSearchParams(query);
    render(<SignInScreen />);
    expect(screen.getByRole("status")).toHaveTextContent(text);
  });
});

describe("sign up", () => {
  async function fillAndSubmit() {
    await userEvent.type(screen.getByLabelText("Email"), "dana@example.test");
    await userEvent.type(screen.getByLabelText("Password"), "a long password");
    await userEvent.click(screen.getByRole("button", { name: "Create account" }));
  }

  test("without email confirmation it goes to sign-in", async () => {
    fake.signUp.mockResolvedValue({ ok: true, data: null });
    render(<SignUpScreen />);
    await waitFor(() => expect(fake.instance).toHaveBeenCalled());
    await fillAndSubmit();
    await waitFor(() => expect(nav.replace).toHaveBeenCalledWith("/sign-in?created=1"));
  });

  test("with email confirmation it goes to the confirm step", async () => {
    fake.instance.mockResolvedValue(instance({}, { email: true, require_email_confirmation: true }));
    fake.signUp.mockResolvedValue({ ok: true, data: null });
    render(<SignUpScreen />);
    await waitFor(() => expect(fake.instance).toHaveBeenCalled());
    await new Promise((resolve) => setTimeout(resolve, 0));
    await fillAndSubmit();
    await waitFor(() => expect(nav.replace).toHaveBeenCalledWith("/confirm"));
    expect(window.sessionStorage.getItem(PENDING_EMAIL_KEY)).toBe("dana@example.test");
  });

  test("a short password is reported", async () => {
    fake.signUp.mockResolvedValue(failure("validation_failed", null, 422));
    render(<SignUpScreen />);
    await fillAndSubmit();
    expect(await screen.findByRole("alert")).toHaveTextContent("12 to 128 characters");
  });
});

describe("confirm", () => {
  test("without a token it offers Resend link", async () => {
    window.sessionStorage.setItem(PENDING_EMAIL_KEY, "dana@example.test");
    fake.resendConfirmation.mockResolvedValue({ ok: true, data: null });
    render(<ConfirmScreen />);
    await userEvent.click(await screen.findByRole("button", { name: "Resend link" }));
    expect(fake.resendConfirmation).toHaveBeenCalledWith("dana@example.test");
    expect(await screen.findByRole("status")).toHaveTextContent("a new link is on its way");
  });

  test("a resend that is rate limited shows the wait", async () => {
    window.sessionStorage.setItem(PENDING_EMAIL_KEY, "dana@example.test");
    fake.resendConfirmation.mockResolvedValue(failure("rate_limited", 90, 429));
    render(<ConfirmScreen />);
    await userEvent.click(await screen.findByRole("button", { name: "Resend link" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Try again in 2 minutes.");
    expect(screen.getByRole("button", { name: /Resend link \(90\)/ })).toBeDisabled();
  });

  test("a good token confirms the address", async () => {
    nav.params = new URLSearchParams("token=abc");
    fake.confirmEmail.mockResolvedValue({ ok: true, data: null });
    render(<ConfirmScreen />);
    expect(await screen.findByText("Email confirmed.")).toBeInTheDocument();
    expect(fake.confirmEmail).toHaveBeenCalledWith("abc");
    expect(screen.getByRole("link", { name: "Sign in" })).toHaveAttribute("href", "/sign-in?confirmed=1");
  });

  test("an expired token says so and still offers Resend link", async () => {
    nav.params = new URLSearchParams("token=abc");
    fake.confirmEmail.mockResolvedValue(failure("token_expired"));
    render(<ConfirmScreen />);
    expect(await screen.findByRole("alert")).toHaveTextContent("This link has expired.");
    expect(screen.getByRole("button", { name: "Resend link" })).toBeInTheDocument();
  });

  test("a resend with storage blocked leaves the address to type", async () => {
    vi.spyOn(Storage.prototype, "getItem").mockImplementation(() => {
      throw new Error("blocked");
    });
    render(<ConfirmScreen />);
    expect(await screen.findByLabelText("Email")).toHaveValue("");
    vi.restoreAllMocks();
  });
});

describe("reset password", () => {
  test("sign-in links to it", () => {
    render(<SignInScreen />);
    expect(screen.getByRole("link", { name: "Forgot your password?" })).toHaveAttribute(
      "href",
      "/reset-password",
    );
  });

  test("without a token it asks for an email and says nothing about the account", async () => {
    fake.requestPasswordReset.mockResolvedValue({ ok: true, data: null });
    render(<ResetPasswordScreen />);
    expect(screen.getByRole("heading", { name: "Reset your password" })).toBeInTheDocument();
    await userEvent.type(screen.getByLabelText("Email"), " dana@example.test ");
    await userEvent.click(screen.getByRole("button", { name: "Send link" }));
    expect(fake.requestPasswordReset).toHaveBeenCalledWith("dana@example.test");
    expect(await screen.findByRole("status")).toHaveTextContent(
      "If that address has an account, a reset link is on its way.",
    );
  });

  test("a request over the limit shows the wait and blocks the form", async () => {
    fake.requestPasswordReset.mockResolvedValue(failure("rate_limited", 90, 429));
    render(<ResetPasswordScreen />);
    await userEvent.type(screen.getByLabelText("Email"), "dana@example.test");
    await userEvent.click(screen.getByRole("button", { name: "Send link" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Try again in 2 minutes.");
    expect(screen.getByRole("button", { name: /Send link \(90\)/ })).toBeDisabled();
  });

  test("with a token it sets the password, drops the token from the address and signs in", async () => {
    nav.params = new URLSearchParams("token=abc");
    window.history.pushState(null, "", "/reset-password?token=abc");
    fake.resetPassword.mockResolvedValue({ ok: true, data: null });
    render(<ResetPasswordScreen />);
    expect(screen.getByRole("heading", { name: "Choose a new password" })).toBeInTheDocument();
    expect(window.location.search).toBe("");
    await userEvent.type(screen.getByLabelText("New password"), "a new long password");
    await userEvent.click(screen.getByRole("button", { name: "Set password" }));
    expect(fake.resetPassword).toHaveBeenCalledWith("abc", "a new long password");
    await waitFor(() => expect(nav.replace).toHaveBeenCalledWith("/sign-in?reset=1"));
  });

  test("a short password is explained and the form stays", async () => {
    nav.params = new URLSearchParams("token=abc");
    fake.resetPassword.mockResolvedValue(failure("validation_failed", null, 422));
    render(<ResetPasswordScreen />);
    await userEvent.type(screen.getByLabelText("New password"), "short");
    await userEvent.click(screen.getByRole("button", { name: "Set password" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("A password has 12 to 128 characters.");
    expect(screen.getByLabelText("New password")).toBeInTheDocument();
    expect(nav.replace).not.toHaveBeenCalled();
  });

  test.each([
    ["token_expired", "This link has expired."],
    ["token_used", "This link was already used."],
    ["token_invalid", "This link doesn't work."],
  ])("a %s link says so and offers a new one", async (code, text) => {
    nav.params = new URLSearchParams("token=abc");
    fake.resetPassword.mockResolvedValue(failure(code));
    render(<ResetPasswordScreen />);
    await userEvent.type(screen.getByLabelText("New password"), "a new long password");
    await userEvent.click(screen.getByRole("button", { name: "Set password" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(text);
    expect(screen.getByRole("button", { name: "Send link" })).toBeInTheDocument();
    expect(nav.replace).not.toHaveBeenCalled();
  });
});

describe("home", () => {
  test("signed out: the landing page links to sign up and sign in", async () => {
    fake.me.mockResolvedValue(failure("not_authenticated", null, 401));
    render(<HomeScreen />);
    expect(await screen.findByRole("heading", { level: 1, name: "Synapse" })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Create an account" })).toHaveAttribute("href", "/sign-up");
    expect(screen.getByRole("link", { name: "Sign in" })).toHaveAttribute("href", "/sign-in");
    expect(screen.getByRole("button", { name: /^Theme:/ })).toBeInTheDocument();
  });

  test("after a deletion request the landing page says the account is being deleted", async () => {
    nav.params = new URLSearchParams("reason=account_deleting");
    fake.me.mockResolvedValue(failure("not_authenticated", null, 401));
    render(<HomeScreen />);
    expect(await screen.findByRole("status")).toHaveTextContent(
      "Your account is being deleted. This finishes within 24 hours.",
    );
    expect(screen.getByRole("link", { name: "Sign in" })).toBeInTheDocument();
  });

  test("the landing page shows no deletion message by default", async () => {
    fake.me.mockResolvedValue(failure("not_authenticated", null, 401));
    render(<HomeScreen />);
    await screen.findByRole("heading", { level: 1, name: "Synapse" });
    expect(screen.queryByRole("status")).toBeNull();
  });

  test("signed in: the app shell with the rail and the dashboard", async () => {
    fake.me.mockResolvedValue({ ok: true, data: ME });
    render(<HomeScreen />);
    expect(await screen.findByRole("heading", { name: "Dashboard" })).toBeInTheDocument();
    for (const name of ["Dashboard", "Topics", "Review", "Memory", "Settings"]) {
      expect(screen.getAllByRole("link", { name })).toHaveLength(2); // rail and bottom bar
    }
    expect(screen.getAllByRole("link", { name: "Dashboard" })[0]).toHaveAttribute("aria-current", "page");
  });

  test("signing out returns to the landing page", async () => {
    fake.me.mockResolvedValue({ ok: true, data: ME });
    fake.signOut.mockResolvedValue({ ok: true, data: null });
    render(<HomeScreen />);
    await screen.findByRole("heading", { name: "Dashboard" });
    await userEvent.click(screen.getAllByRole("button", { name: "Account" })[0]!);
    await userEvent.click(await screen.findByRole("menuitem", { name: "Sign out" }));
    expect(await screen.findByRole("link", { name: "Create an account" })).toBeInTheDocument();
    expect(fake.signOut).toHaveBeenCalled();
  });

  test("the theme toggle switches and remembers the theme", async () => {
    fake.me.mockResolvedValue({ ok: true, data: ME });
    render(<HomeScreen />);
    await screen.findByRole("heading", { name: "Dashboard" });
    await userEvent.click(screen.getAllByRole("button", { name: /^Theme/ })[0]!);
    await userEvent.click(await screen.findByRole("menuitemradio", { name: "Dark" }));
    expect(document.documentElement).toHaveClass("dark");
    expect(window.localStorage.getItem("synapse-theme")).toBe("dark");
  });
});

describe("failure handling", () => {
  test("a failed sign-out shows an error and stays signed in", async () => {
    fake.me.mockResolvedValue({ ok: true, data: ME });
    fake.signOut.mockResolvedValue(failure("network_error", null, 0));
    render(<HomeScreen />);
    await screen.findByRole("heading", { name: "Dashboard" });
    await userEvent.click(screen.getAllByRole("button", { name: "Account" })[0]!);
    await userEvent.click(await screen.findByRole("menuitem", { name: "Sign out" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Can't reach Synapse");
    expect(screen.queryByRole("link", { name: "Create an account" })).toBeNull();
  });

  test("an API outage on / shows an error with Try again, not the landing page", async () => {
    fake.me.mockResolvedValueOnce(failure("internal_error", null, 500));
    fake.me.mockResolvedValueOnce({ ok: true, data: ME });
    render(<HomeScreen />);
    expect(await screen.findByRole("alert")).toHaveTextContent("Can't reach Synapse");
    expect(screen.queryByRole("link", { name: "Create an account" })).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(await screen.findByRole("heading", { name: "Dashboard" })).toBeInTheDocument();
    expect(fake.me).toHaveBeenCalledTimes(2);
  });

  test("the confirm call runs once per token, even if the effect runs twice", async () => {
    nav.params = new URLSearchParams("token=abc");
    window.history.pushState(null, "", "/confirm?token=abc");
    fake.confirmEmail.mockResolvedValue({ ok: true, data: null });
    render(
      <StrictMode>
        <ConfirmScreen />
      </StrictMode>,
    );
    expect(await screen.findByText("Email confirmed.")).toBeInTheDocument();
    expect(fake.confirmEmail).toHaveBeenCalledTimes(1);
    expect(window.location.search).toBe("");
  });

  test("sign-up asks for the instance again when it had not answered", async () => {
    fake.instance.mockReturnValueOnce(new Promise(() => {}));
    fake.instance.mockResolvedValueOnce(instance({}, { email: true, require_email_confirmation: true }));
    fake.signUp.mockResolvedValue({ ok: true, data: null });
    render(<SignUpScreen />);
    await userEvent.type(screen.getByLabelText("Email"), "dana@example.test");
    await userEvent.type(screen.getByLabelText("Password"), "a long password");
    await userEvent.click(screen.getByRole("button", { name: "Create account" }));
    await waitFor(() => expect(nav.replace).toHaveBeenCalledWith("/confirm"));
    expect(fake.instance).toHaveBeenCalledTimes(2);
  });

  test("sign-up goes to the confirm step when the instance cannot be read", async () => {
    fake.instance.mockReturnValueOnce(new Promise(() => {}));
    fake.instance.mockResolvedValueOnce(failure("network_error", null, 0));
    fake.signUp.mockResolvedValue({ ok: true, data: null });
    render(<SignUpScreen />);
    await userEvent.type(screen.getByLabelText("Email"), "dana@example.test");
    await userEvent.type(screen.getByLabelText("Password"), "a long password");
    await userEvent.click(screen.getByRole("button", { name: "Create account" }));
    await waitFor(() => expect(nav.replace).toHaveBeenCalledWith("/confirm"));
  });

  test("the rail has the theme toggle, and rail links match whole path segments", async () => {
    fake.me.mockResolvedValue({ ok: true, data: ME });
    render(<HomeScreen />);
    await screen.findByRole("heading", { name: "Dashboard" });
    // The phone bottom bar leaves the toggle to the settings page.
    expect(screen.getAllByRole("button", { name: /^Theme/ })).toHaveLength(1);
    expect(isActive("/topics", "/topics")).toBe(true);
    expect(isActive("/topics/abc", "/topics")).toBe(true);
    expect(isActive("/topics-old", "/topics")).toBe(false);
    expect(isActive("/x", "/")).toBe(false);
  });
});
