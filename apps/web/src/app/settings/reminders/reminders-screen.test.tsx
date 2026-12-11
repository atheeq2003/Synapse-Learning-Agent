import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, test, vi } from "vitest";

import type { Reminders, Result } from "@/lib/api";

vi.mock("next/navigation", () => ({
  useRouter: () => ({ replace: vi.fn(), push: vi.fn() }),
  usePathname: () => "/settings/reminders",
}));

const fake = vi.hoisted(() => ({
  instance: vi.fn(),
  me: vi.fn(),
  status: vi.fn(),
  reviewSummary: vi.fn(),
  reminders: vi.fn(),
  saveReminders: vi.fn(),
}));
vi.mock("@/lib/api", async (original) => ({
  ...(await original<typeof import("@/lib/api")>()),
  api: () => fake,
}));

import { RemindersScreen } from "./reminders-screen";

const ok = <T,>(data: T): Result<T> => ({ ok: true, data });
const SAVED: Reminders = { enabled: true, hour: 8, timezone: "Europe/London" };

function instance(reminders: boolean) {
  return ok({
    mode: "hosted",
    flags: { budgets: false, demo: false, byo_keys: false, email: true, reminders },
    oauth_providers: [],
  });
}

beforeEach(() => {
  vi.resetAllMocks();
  fake.reviewSummary.mockResolvedValue({ ok: true, data: { due: 0, next_due_at: null } });
  fake.me.mockResolvedValue(
    ok({ id: "1", email: "dana@example.test", email_confirmed: true, created_at: "x" }),
  );
  fake.status.mockResolvedValue(ok({ breaker_open: false, resets_at: null }));
  fake.reminders.mockResolvedValue(ok(SAVED));
});

describe("reminder settings", () => {
  test("shows the saved hour and turns the section off when the instance has no reminders", async () => {
    fake.instance.mockResolvedValue(instance(false));
    render(<RemindersScreen />);
    expect(
      await screen.findByText("Review reminders are not available on this instance."),
    ).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Save reminders" })).not.toBeInTheDocument();
    expect(fake.reminders).not.toHaveBeenCalled();
  });

  test("loads the saved settings", async () => {
    fake.instance.mockResolvedValue(instance(true));
    fake.reminders.mockResolvedValue(ok({ enabled: false, hour: 19, timezone: "Europe/London" }));
    render(<RemindersScreen />);
    const hour = await screen.findByLabelText("Reminder time");
    await waitFor(() => expect(hour).toHaveValue("19"));
    expect(screen.getByLabelText("Send me a reminder when reviews are due")).not.toBeChecked();
    expect(screen.getByText(/One email a day/)).toHaveTextContent("Times are in Europe/London.");
  });

  test("saves a new hour with the browser zone, and turning off disables the hour", async () => {
    fake.instance.mockResolvedValue(instance(true));
    fake.saveReminders.mockResolvedValue(
      ok({ enabled: false, hour: 18, timezone: "Europe/London" }),
    );
    render(<RemindersScreen />);
    const hour = await screen.findByLabelText("Reminder time");

    fireEvent.change(hour, { target: { value: "18" } });
    await userEvent.click(screen.getByLabelText("Send me a reminder when reviews are due"));
    expect(hour).toBeDisabled();
    await userEvent.click(screen.getByRole("button", { name: "Save reminders" }));

    await waitFor(() =>
      expect(fake.saveReminders).toHaveBeenCalledWith({
        enabled: false,
        hour: 18,
        timezone: expect.any(String),
      }),
    );
    expect(await screen.findByText("Saved.")).toBeInTheDocument();
  });

  test("a refused save is shown and nothing is claimed as saved", async () => {
    fake.instance.mockResolvedValue(instance(true));
    fake.saveReminders.mockResolvedValue({
      ok: false,
      code: "reminder_settings_invalid",
      retryAfter: null,
      status: 422,
    });
    render(<RemindersScreen />);
    await screen.findByLabelText("Reminder time");
    await userEvent.click(screen.getByRole("button", { name: "Save reminders" }));
    expect(await screen.findByRole("alert")).toBeInTheDocument();
    expect(screen.queryByText("Saved.")).not.toBeInTheDocument();
  });
});
