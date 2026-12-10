import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, test, vi } from "vitest";

import type { AccessLogEvent, AccessLogPage, Result } from "@/lib/api";

const nav = vi.hoisted(() => ({ router: { replace: vi.fn() } }));
vi.mock("next/navigation", () => ({
  useRouter: () => nav.router,
  useSearchParams: () => new URLSearchParams(),
  usePathname: () => "/settings/access-log",
}));

const fake = vi.hoisted(() => ({
  instance: vi.fn(),
  status: vi.fn(),
  usage: vi.fn(),
  me: vi.fn(),
  accessLog: vi.fn(),
  signOut: vi.fn(),
  reviewSummary: vi.fn(),
}));
vi.mock("@/lib/api", async (original) => ({
  ...(await original<typeof import("@/lib/api")>()),
  api: () => fake,
}));

import { AccessLogScreen } from "./access-log-screen";

const event = (over: Partial<AccessLogEvent>): AccessLogEvent => ({
  id: "e1",
  occurred_at: "2026-12-09T10:00:00Z",
  event: "export_requested",
  result: "success",
  ...over,
});
const page = (items: AccessLogEvent[], next_cursor: string | null = null): Result<AccessLogPage> => ({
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
  // The app rail asks for the review count on every page.
  fake.reviewSummary.mockResolvedValue({
    ok: true,
    data: { due: 0, next_due_at: null },
  });
});

describe("access log page", () => {
  test("shows time, event and result in plain words, newest first as the API sends them", async () => {
    fake.accessLog.mockResolvedValue(
      page([
        event({ id: "a", event: "export_downloaded" }),
        event({ id: "b", event: "export_requested" }),
      ]),
    );
    render(<AccessLogScreen />);
    const table = await screen.findByRole("table");
    const rows = within(table).getAllByRole("row");
    expect(rows).toHaveLength(3); // the header and two entries
    expect(within(rows[0]!).getByText("Time")).toBeInTheDocument();
    expect(within(rows[1]!).getByText("Export downloaded")).toBeInTheDocument();
    expect(within(rows[1]!).getByText("Succeeded")).toBeInTheDocument();
    expect(within(rows[2]!).getByText("Export requested")).toBeInTheDocument();
    expect(fake.accessLog).toHaveBeenCalledWith(null);
  });

  test("an unknown event name shows as Other event, never the raw name", async () => {
    fake.accessLog.mockResolvedValue(
      page([event({ id: "x", event: "some_new_thing", result: "failure" })]),
    );
    render(<AccessLogScreen />);
    expect(await screen.findByText("Other event")).toBeInTheDocument();
    expect(screen.queryByText("some_new_thing")).toBeNull();
    expect(screen.getByText("Failed")).toBeInTheDocument();
  });

  test("no entries reads No security events yet.", async () => {
    fake.accessLog.mockResolvedValue(page([]));
    render(<AccessLogScreen />);
    expect(await screen.findByText("No security events yet.")).toBeInTheDocument();
    expect(screen.queryByRole("table")).toBeNull();
    expect(screen.queryByRole("button", { name: "Load more" })).toBeNull();
  });

  test("Load more asks for the next cursor and appends the rows", async () => {
    fake.accessLog
      .mockResolvedValueOnce(page([event({ id: "a", event: "sign_in" })], "c1"))
      .mockResolvedValueOnce(page([event({ id: "b", event: "memory_reset" })]));
    render(<AccessLogScreen />);
    await userEvent.click(await screen.findByRole("button", { name: "Load more" }));
    expect(fake.accessLog).toHaveBeenLastCalledWith("c1");
    expect(await screen.findByText("Memory reset")).toBeInTheDocument();
    await waitFor(() => expect(screen.getAllByRole("row")).toHaveLength(3));
    expect(screen.queryByRole("button", { name: "Load more" })).toBeNull();
  });

  test("a failed first load offers Try again", async () => {
    fake.accessLog.mockResolvedValueOnce(failure("network_error", 0));
    fake.accessLog.mockResolvedValueOnce(page([event({ id: "a" })]));
    render(<AccessLogScreen />);
    expect(await screen.findByRole("alert")).toHaveTextContent("Can't reach Synapse");
    await userEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(await screen.findByText("Export requested")).toBeInTheDocument();
  });
});
