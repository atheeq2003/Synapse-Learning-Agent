import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, test, vi } from "vitest";

import type { LearnerKey, Result } from "@/lib/api";

vi.mock("next/navigation", () => ({
  useRouter: () => ({ replace: vi.fn(), push: vi.fn() }),
  usePathname: () => "/settings/llm-key",
}));

const fake = vi.hoisted(() => ({
  instance: vi.fn(),
  me: vi.fn(),
  status: vi.fn(),
  reviewSummary: vi.fn(),
  llmKeys: vi.fn(),
  saveLlmKey: vi.fn(),
  deleteLlmKey: vi.fn(),
}));
vi.mock("@/lib/api", async (original) => ({
  ...(await original<typeof import("@/lib/api")>()),
  api: () => fake,
}));

import { SettingsScreen } from "../settings-screen";
import { LlmKeyScreen } from "./llm-key-screen";

// An obvious fake, never a credential.
const FAKE_KEY = "sk-ant-fake-web-test-key-0000000000"; // gitleaks:allow (fake test key)
const SAVED: LearnerKey = { provider: "anthropic", last_four: "0000", added_on: "2026-12-09" };

const ok = <T,>(data: T): Result<T> => ({ ok: true, data });
const failure = (code: string, status = 422): Result<never> => ({
  ok: false,
  code,
  retryAfter: null,
  status,
});

function instance(byoKeys: boolean) {
  return ok({
    mode: "hosted",
    flags: { budgets: false, demo: false, byo_keys: byoKeys, email: true },
    oauth_providers: [],
  });
}

beforeEach(() => {
  vi.resetAllMocks();
  // The app rail asks for the review count on every page.
  fake.reviewSummary.mockResolvedValue({ ok: true, data: { due: 0, next_due_at: null } });
  fake.me.mockResolvedValue(
    ok({ id: "1", email: "dana@example.test", email_confirmed: true, created_at: "x" }),
  );
  fake.status.mockResolvedValue(ok({ breaker_open: false, resets_at: "2027-01-01T00:00:00Z" }));
  fake.llmKeys.mockResolvedValue(ok([]));
});

describe("LLM key settings", () => {
  test("the section is hidden when learner keys are off", async () => {
    fake.instance.mockResolvedValue(instance(false));
    render(<LlmKeyScreen />);
    expect(
      await screen.findByText("This instance does not let you add your own LLM key."),
    ).toBeInTheDocument();
    expect(screen.queryByLabelText("API key")).not.toBeInTheDocument();
    expect(fake.llmKeys).not.toHaveBeenCalled();
  });

  test("the settings page has an appearance row with the theme toggle", async () => {
    fake.instance.mockResolvedValue(instance(false));
    render(<SettingsScreen />);
    expect(await screen.findByRole("heading", { name: "Appearance" })).toBeInTheDocument();
    // The rail's toggle and the settings page's toggle: two in all.
    expect(screen.getAllByRole("button", { name: /^Theme:/ })).toHaveLength(2);
  });

  test("the settings list offers the LLM key link only when learner keys are on", async () => {
    fake.instance.mockResolvedValue(instance(false));
    const { unmount } = render(<SettingsScreen />);
    await waitFor(() => expect(fake.instance).toHaveBeenCalled());
    expect(screen.queryByRole("link", { name: "LLM key" })).not.toBeInTheDocument();
    unmount();

    fake.instance.mockResolvedValue(instance(true));
    render(<SettingsScreen />);
    expect(await screen.findByRole("link", { name: "LLM key" })).toHaveAttribute(
      "href",
      "/settings/llm-key",
    );
  });

  test("a saved key shows its last four characters and date, never the key", async () => {
    fake.instance.mockResolvedValue(instance(true));
    fake.llmKeys.mockResolvedValue(ok([SAVED]));
    render(<LlmKeyScreen />);
    expect(
      await screen.findByText("Saved: Anthropic key ending in •••• 0000, added on 2026-12-09."),
    ).toBeInTheDocument();
    expect(screen.queryByText(FAKE_KEY)).not.toBeInTheDocument();
  });

  test("saving sends the key once, then clears the field and never shows it again", async () => {
    fake.instance.mockResolvedValue(instance(true));
    fake.saveLlmKey.mockResolvedValue(ok(SAVED));
    render(<LlmKeyScreen />);
    const field = await screen.findByLabelText("API key");
    expect(field).toHaveAttribute("type", "password");

    // One change event: typing 40 characters one by one is slow under a loaded test run.
    fireEvent.change(field, { target: { value: FAKE_KEY } });
    await userEvent.setup().click(screen.getByRole("button", { name: "Save key" }));

    await waitFor(() => expect(fake.saveLlmKey).toHaveBeenCalledTimes(1));
    const [provider, sent] = fake.saveLlmKey.mock.calls[0] as [string, string, string];
    expect(provider).toBe("anthropic");
    expect(sent).toBe(FAKE_KEY);
    await waitFor(() => expect(screen.getByLabelText("API key")).toHaveValue(""));
    expect(screen.queryByDisplayValue(FAKE_KEY)).not.toBeInTheDocument();
    expect(
      await screen.findByText("Saved: Anthropic key ending in •••• 0000, added on 2026-12-09."),
    ).toBeInTheDocument();
  });

  test("a rejected key shows the error that names it and still clears the field", async () => {
    fake.instance.mockResolvedValue(instance(true));
    fake.saveLlmKey.mockResolvedValue(failure("byo_key_invalid"));
    render(<LlmKeyScreen />);
    fireEvent.change(await screen.findByLabelText("API key"), { target: { value: FAKE_KEY } });
    await userEvent.setup().click(screen.getByRole("button", { name: "Save key" }));

    const alert = await screen.findByRole("alert");
    expect(within(alert).getByText(/Anthropic key was rejected/)).toBeInTheDocument();
    expect(screen.getByLabelText("API key")).toHaveValue("");
  });

  test("a malformed key is refused with its own message", async () => {
    fake.instance.mockResolvedValue(instance(true));
    fake.saveLlmKey.mockResolvedValue(failure("byo_key_format"));
    render(<LlmKeyScreen />);
    const user = userEvent.setup();
    await user.type(await screen.findByLabelText("API key"), "nope");
    await user.click(screen.getByRole("button", { name: "Save key" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "That does not look like a provider key.",
    );
  });

  test("delete removes the saved key", async () => {
    fake.instance.mockResolvedValue(instance(true));
    fake.llmKeys.mockResolvedValue(ok([SAVED]));
    fake.deleteLlmKey.mockResolvedValue(ok(null));
    render(<LlmKeyScreen />);
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Delete key" }));
    await waitFor(() => expect(fake.deleteLlmKey).toHaveBeenCalledWith("anthropic"));
    expect(await screen.findByText("No key saved.")).toBeInTheDocument();
  });
});
