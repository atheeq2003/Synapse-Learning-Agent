import { render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, test, vi } from "vitest";

import type { Instance, Result } from "@/lib/api";

vi.mock("next/navigation", () => ({
  useRouter: () => ({ replace: vi.fn(), push: vi.fn() }),
  usePathname: () => "/settings",
}));

const fake = vi.hoisted(() => ({
  instance: vi.fn(),
  me: vi.fn(),
  usage: vi.fn(),
  status: vi.fn(),
  reviewSummary: vi.fn(),
}));
vi.mock("@/lib/api", async (original) => ({
  ...(await original<typeof import("@/lib/api")>()),
  api: () => fake,
}));

import { SettingsScreen } from "./settings-screen";

const ok = <T,>(data: T): Result<T> => ({ ok: true, data });

// What a self-hosted instance with no email provider reports: every optional feature off, but the
// agent layer, which is on in both modes unless its setting turns it off.
const SELF_HOST: Instance = {
  mode: "self_host",
  oauth_providers: [],
  flags: {
    agents: true,
    billing: false,
    budgets: false,
    byo_keys: false,
    demo: false,
    email: false,
    push: false,
    reminders: false,
    require_email_confirmation: false,
  },
};

beforeEach(() => {
  vi.resetAllMocks();
  fake.instance.mockResolvedValue(ok(SELF_HOST));
  fake.me.mockResolvedValue(
    ok({ id: "1", email: "dana@example.test", email_confirmed: true, created_at: "x" }),
  );
  fake.usage.mockResolvedValue(ok({ used_micro_usd: 0, limit_micro_usd: null, resets_on: null }));
  fake.status.mockResolvedValue(ok({ breaker_open: false, resets_at: null }));
  fake.reviewSummary.mockResolvedValue(ok({ due: 0, next_due_at: null }));
});

describe("settings on a self-hosted instance", () => {
  test("offers only the pages that instance runs", async () => {
    render(<SettingsScreen />);
    expect(await screen.findByRole("link", { name: "Sessions" })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Access log" })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Delete account" })).toBeInTheDocument();
    expect(screen.queryByRole("link", { name: "Reminders" })).not.toBeInTheDocument();
    expect(screen.queryByRole("link", { name: "LLM key" })).not.toBeInTheDocument();
  });

  test("shows no usage or budget line when budgets are off", async () => {
    render(<SettingsScreen />);
    await screen.findByRole("link", { name: "Sessions" });
    await waitFor(() => expect(fake.instance).toHaveBeenCalled());
    expect(screen.queryByRole("heading", { name: "Usage" })).not.toBeInTheDocument();
    expect(fake.usage).not.toHaveBeenCalled();
  });
});
