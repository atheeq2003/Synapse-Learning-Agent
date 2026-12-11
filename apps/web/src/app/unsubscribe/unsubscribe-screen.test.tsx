import { render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, test, vi } from "vitest";

import type { Result } from "@/lib/api";

const nav = vi.hoisted(() => ({ token: null as string | null }));
vi.mock("next/navigation", () => ({
  useSearchParams: () => new URLSearchParams(nav.token === null ? "" : `token=${nav.token}`),
}));

const fake = vi.hoisted(() => ({ unsubscribeReminders: vi.fn() }));
vi.mock("@/lib/api", async (original) => ({
  ...(await original<typeof import("@/lib/api")>()),
  api: () => fake,
}));

import { UnsubscribeScreen } from "./unsubscribe-screen";

const FAKE_TOKEN = "00000000-0000-7000-8000-000000000001.0000fake"; // an obvious fake

beforeEach(() => {
  vi.resetAllMocks();
  nav.token = FAKE_TOKEN;
});

describe("the unsubscribe link", () => {
  test("turns reminders off once with the token and says so, with no sign-in", async () => {
    const ok: Result<unknown> = { ok: true, data: undefined };
    fake.unsubscribeReminders.mockResolvedValue(ok);
    render(<UnsubscribeScreen />);
    expect(await screen.findByText(/Reminders are off/)).toBeInTheDocument();
    expect(fake.unsubscribeReminders).toHaveBeenCalledTimes(1);
    expect(fake.unsubscribeReminders).toHaveBeenCalledWith(FAKE_TOKEN);
  });

  test("a refused token is shown as a problem, not as turned off", async () => {
    fake.unsubscribeReminders.mockResolvedValue({
      ok: false,
      code: "reminder_link_invalid",
      retryAfter: null,
      status: 400,
    });
    render(<UnsubscribeScreen />);
    expect(await screen.findByRole("alert")).toBeInTheDocument();
    expect(screen.queryByText(/Reminders are off/)).not.toBeInTheDocument();
  });

  test("without a token nothing is called", async () => {
    nav.token = null;
    render(<UnsubscribeScreen />);
    await waitFor(() =>
      expect(screen.getByText(/This link is not valid/)).toBeInTheDocument(),
    );
    expect(fake.unsubscribeReminders).not.toHaveBeenCalled();
  });
});
