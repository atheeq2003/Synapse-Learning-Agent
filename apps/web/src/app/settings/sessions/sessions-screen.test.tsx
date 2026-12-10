import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, test, vi } from "vitest";

import type { Result, SessionItem, SessionList } from "@/lib/api";
import { lastActiveText, placeText } from "@/lib/sessions";

const nav = vi.hoisted(() => ({ router: { replace: vi.fn() } }));
vi.mock("next/navigation", () => ({
  useRouter: () => nav.router,
  useSearchParams: () => new URLSearchParams(),
  usePathname: () => "/settings/sessions",
}));

const fake = vi.hoisted(() => ({
  instance: vi.fn(),
  status: vi.fn(),
  reviewSummary: vi.fn(),
  usage: vi.fn(),
  me: vi.fn(),
  sessions: vi.fn(),
  revokeSession: vi.fn(),
  signOut: vi.fn(),
}));
vi.mock("@/lib/api", async (original) => ({
  ...(await original<typeof import("@/lib/api")>()),
  api: () => fake,
}));

import { SettingsScreen } from "../settings-screen";
import { SessionsScreen } from "./sessions-screen";

const item = (over: Partial<SessionItem>): SessionItem => ({
  id: "s1",
  device: "Chrome on Windows",
  country: "DE",
  created_at: "2026-12-01T10:00:00Z",
  last_seen_at: "2026-12-01T10:00:00Z",
  current: false,
  ...over,
});
const page = (items: SessionItem[], next_cursor: string | null = null): Result<SessionList> => ({
  ok: true,
  data: { items, next_cursor },
});
const failure = (code: string, status = 400): Result<never> => ({
  ok: false,
  code,
  retryAfter: null,
  status,
});

beforeEach(() => {
  vi.resetAllMocks();
  // The app rail asks for the review count on every page.
  fake.reviewSummary.mockResolvedValue({ ok: true, data: { due: 0, next_due_at: null } });
  fake.instance.mockResolvedValue({
    ok: true,
    data: { mode: "self_host", flags: { budgets: false }, oauth_providers: [] },
  });
  fake.me.mockResolvedValue({
    ok: true,
    data: { id: "1", email: "dana@example.test", email_confirmed: true, created_at: "x" },
  });
  fake.status.mockResolvedValue({
    ok: true,
    data: { breaker_open: false, resets_at: "2026-12-04T00:00:00Z" },
  });
});

describe("sessions page", () => {
  test("marks this device and gives only other rows a sign-out button", async () => {
    fake.sessions.mockResolvedValue(
      page([item({ id: "a", current: true }), item({ id: "b", device: "Safari on iOS", country: null })]),
    );
    render(<SessionsScreen />);
    expect(await screen.findByText("This device")).toBeInTheDocument();
    const [mine, other] = screen.getAllByRole("listitem") as [HTMLElement, HTMLElement];
    expect(within(mine).queryByRole("button")).toBeNull();
    expect(within(other).getByText(/Unknown location/)).toBeInTheDocument();
    expect(within(other).getByRole("button", { name: /Sign out Safari on iOS/ })).toBeInTheDocument();
    expect(within(mine).getByText(/Germany/)).toBeInTheDocument();
  });

  test("revoking removes the row", async () => {
    fake.sessions.mockResolvedValue(page([item({ id: "a", current: true }), item({ id: "b" })]));
    fake.revokeSession.mockResolvedValue({ ok: true, data: undefined });
    render(<SessionsScreen />);
    await userEvent.click(await screen.findByRole("button", { name: /Sign out Chrome/ }));
    expect(fake.revokeSession).toHaveBeenCalledWith("b");
    await waitFor(() => expect(screen.getAllByRole("listitem")).toHaveLength(1));
  });

  test("a session that is already gone leaves the list too", async () => {
    fake.sessions.mockResolvedValue(page([item({ id: "a", current: true }), item({ id: "b" })]));
    fake.revokeSession.mockResolvedValue(failure("not_found", 404));
    render(<SessionsScreen />);
    await userEvent.click(await screen.findByRole("button", { name: /Sign out Chrome/ }));
    await waitFor(() => expect(screen.getAllByRole("listitem")).toHaveLength(1));
    expect(screen.queryByRole("alert")).toBeNull();
  });

  test("a failed revoke keeps the row and says so", async () => {
    fake.sessions.mockResolvedValue(page([item({ id: "a", current: true }), item({ id: "b" })]));
    fake.revokeSession.mockResolvedValue(failure("network_error", 0));
    render(<SessionsScreen />);
    await userEvent.click(await screen.findByRole("button", { name: /Sign out Chrome/ }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Can't reach Synapse");
    expect(screen.getAllByRole("listitem")).toHaveLength(2);
  });

  test("Load more asks for the next cursor and appends", async () => {
    fake.sessions
      .mockResolvedValueOnce(page([item({ id: "a", current: true })], "c1"))
      .mockResolvedValueOnce(page([item({ id: "b", device: "Firefox on Linux" })]));
    render(<SessionsScreen />);
    await userEvent.click(await screen.findByRole("button", { name: "Load more" }));
    expect(fake.sessions).toHaveBeenLastCalledWith("c1");
    expect(await screen.findByText("Firefox on Linux")).toBeInTheDocument();
    expect(screen.getAllByRole("listitem")).toHaveLength(2);
    expect(screen.queryByRole("button", { name: "Load more" })).toBeNull();
  });

  test("a failed load shows the problem", async () => {
    fake.sessions.mockResolvedValue(failure("network_error", 0));
    render(<SessionsScreen />);
    expect(await screen.findByRole("alert")).toHaveTextContent("Can't reach Synapse");
    expect(screen.queryByText("Loading sessions…")).toBeNull();
  });

  test("a failed first load can be tried again", async () => {
    fake.sessions
      .mockResolvedValueOnce(failure("network_error", 0))
      .mockResolvedValue(page([item({ id: "a", current: true, device: "Firefox on Linux" })]));
    render(<SessionsScreen />);
    await userEvent.click(await screen.findByRole("button", { name: "Try again" }));
    expect(await screen.findByText("Firefox on Linux")).toBeInTheDocument();
    expect(screen.queryByRole("alert")).toBeNull();
  });
});

describe("signed-in settings pages", () => {
  test("without a session they go to sign-in", async () => {
    fake.me.mockResolvedValue({ ok: false, code: "not_authenticated", retryAfter: null, status: 401 });
    render(<SessionsScreen />);
    await waitFor(() => expect(nav.router.replace).toHaveBeenCalledWith("/sign-in"));
    expect(fake.sessions).not.toHaveBeenCalled();
  });

  test("an unreachable API shows one message", async () => {
    fake.me.mockResolvedValue({ ok: false, code: "network_error", retryAfter: null, status: 0 });
    render(<SessionsScreen />);
    expect(await screen.findByRole("alert")).toHaveTextContent("Can't reach Synapse");
  });

  test("settings link to sessions", async () => {
    render(<SettingsScreen />);
    expect(await screen.findByRole("link", { name: "Sessions" })).toHaveAttribute(
      "href",
      "/settings/sessions",
    );
  });
});

describe("usage line", () => {
  const hosted = {
    ok: true,
    data: { mode: "hosted", flags: { budgets: true }, oauth_providers: [] },
  };

  test("reads the spend, the limit and the reset day", async () => {
    fake.instance.mockResolvedValue(hosted);
    fake.usage.mockResolvedValue({
      ok: true,
      data: { used_micro_usd: 310_000, limit_micro_usd: 500_000, resets_on: "2027-01-01" },
    });
    render(<SettingsScreen />);
    expect(await screen.findByText("$0.31 of $0.50 used · resets 1 Jan")).toBeInTheDocument();
  });

  test("is absent when the instance runs no budgets", async () => {
    render(<SettingsScreen />);
    await screen.findByRole("link", { name: "Sessions" });
    await waitFor(() => expect(fake.instance).toHaveBeenCalled());
    expect(fake.usage).not.toHaveBeenCalled();
    expect(screen.queryByText("Usage")).not.toBeInTheDocument();
  });

  test("is absent when usage cannot be read", async () => {
    fake.instance.mockResolvedValue(hosted);
    fake.usage.mockResolvedValue(failure("network_error", 0));
    render(<SettingsScreen />);
    await waitFor(() => expect(fake.usage).toHaveBeenCalled());
    expect(screen.queryByText("Usage")).not.toBeInTheDocument();
  });
});

describe("system banner", () => {
  const hosted = {
    ok: true,
    data: { mode: "hosted", flags: { budgets: true }, oauth_providers: [] },
  };
  const spent = {
    ok: true,
    data: { used_micro_usd: 500_000, limit_micro_usd: 500_000, resets_on: "2027-01-01" },
  };
  const tripped = {
    ok: true,
    data: { breaker_open: true, resets_at: "2026-12-04T00:00:00Z" },
  };

  test("an open breaker shows its banner with the reset time and no dismiss", async () => {
    fake.instance.mockResolvedValue(hosted);
    fake.usage.mockResolvedValue(failure("network_error", 0));
    fake.status.mockResolvedValue(tripped);
    render(<SettingsScreen />);
    expect(await screen.findByText(/spending limit for today.*back at 00:00 UTC/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Dismiss" })).not.toBeInTheDocument();
  });

  test("the breaker banner wins over a spent budget, one banner at a time", async () => {
    fake.instance.mockResolvedValue(hosted);
    fake.usage.mockResolvedValue(spent);
    fake.status.mockResolvedValue(tripped);
    render(<SettingsScreen />);
    await screen.findByText(/spending limit for today/);
    expect(screen.queryByText(/used this month's budget/)).not.toBeInTheDocument();
    expect(screen.getAllByRole("status")).toHaveLength(1);
  });

  test("a spent budget shows its banner and it can be dismissed", async () => {
    fake.instance.mockResolvedValue(hosted);
    fake.usage.mockResolvedValue(spent);
    render(<SettingsScreen />);
    expect(await screen.findByText(/used this month's budget/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Dismiss" }));
    expect(screen.queryByText(/used this month's budget/)).not.toBeInTheDocument();
  });

  test("no banner when nothing is wrong or the status cannot be read", async () => {
    render(<SettingsScreen />);
    await screen.findByRole("link", { name: "Sessions" });
    expect(screen.queryByRole("status")).not.toBeInTheDocument();
  });

  test("no banner when the status call fails", async () => {
    fake.status.mockResolvedValue(failure("network_error", 0));
    render(<SettingsScreen />);
    await screen.findByRole("link", { name: "Sessions" });
    await waitFor(() => expect(fake.status).toHaveBeenCalled());
    expect(screen.queryByRole("status")).not.toBeInTheDocument();
  });
});

describe("session wording", () => {
  test("place names", () => {
    expect(placeText("DE")).toBe("Germany");
    expect(placeText(null)).toBe("Unknown location");
    expect(placeText("not a region")).toBe("Unknown location");
  });

  test("last active", () => {
    const now = new Date("2026-12-02T12:00:00Z");
    expect(lastActiveText("2026-12-02T11:58:00Z", now)).toBe("Active now");
    // Noon UTC is the same calendar day in every time zone the runner could be in.
    expect(lastActiveText("2026-12-01T12:00:00Z", now)).toMatch(/Dec 1, 2026/);
  });
});
