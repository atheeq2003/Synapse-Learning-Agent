import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, test, vi } from "vitest";

import { DemoProvider } from "@/components/demo-context";
import { ExportPanel } from "@/components/memory/export-panel";
import { ResetPanel } from "@/components/memory/reset-panel";
import { Composer } from "@/components/tutor/composer";
import { DeleteAccount } from "@/app/settings/delete-account/delete-account-screen";
import { SystemBanner } from "@/components/system-banner";
import { DEMO_WRITE_TOOLTIP } from "@/lib/demo";

const fake = vi.hoisted(() => ({
  instance: vi.fn(),
  status: vi.fn(),
  usage: vi.fn(),
  exportStatus: vi.fn(),
  resetStatus: vi.fn(),
}));

vi.mock("@/lib/api", async (original) => ({
  ...(await original<typeof import("@/lib/api")>()),
  api: () => fake,
}));

vi.mock("next/link", () => ({
  default: ({ href, children, ...rest }: { href: string; children: React.ReactNode }) => (
    <a href={href} {...rest}>
      {children}
    </a>
  ),
}));

beforeEach(() => {
  fake.instance.mockResolvedValue({
    ok: true,
    data: { mode: "hosted", oauth_providers: [], flags: { budgets: false } },
  });
  fake.status.mockResolvedValue({ ok: true, data: { breaker_open: false, resets_at: null } });
  fake.usage.mockResolvedValue({ ok: false, code: "x", retryAfter: null, status: 500 });
});

describe("the visitor's banner", () => {
  test("says read-only, links to sign-up, and cannot be dismissed", async () => {
    render(
      <DemoProvider isDemo>
        <SystemBanner />
      </DemoProvider>,
    );
    const banner = await screen.findByRole("status");
    expect(banner).toHaveTextContent("You're viewing a demo learner's history. Read-only.");
    expect(screen.getByRole("link", { name: "Sign up" })).toHaveAttribute("href", "/sign-up");
    expect(screen.queryByRole("button", { name: "Dismiss" })).toBeNull();
  });

  test("a learner sees no demo banner", async () => {
    render(
      <DemoProvider isDemo={false}>
        <SystemBanner />
      </DemoProvider>,
    );
    // Give the status read a chance to settle; nothing is true, so nothing shows.
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(screen.queryByRole("status")).toBeNull();
  });
});

describe("the visitor's write controls", () => {
  test("the tutor's message box and Send are visible and disabled, with the tooltip", () => {
    render(
      <DemoProvider isDemo>
        <Composer disabled={false} waiting={false} onSend={vi.fn()} />
      </DemoProvider>,
    );
    expect(screen.getByRole("textbox", { name: "Message the tutor" })).toBeDisabled();
    const send = screen.getByRole("button", { name: "Send" });
    expect(send).toBeDisabled();
    expect(send).toHaveAttribute("title", DEMO_WRITE_TOOLTIP);
  });

  test("a learner can type and send", async () => {
    const onSend = vi.fn();
    render(
      <DemoProvider isDemo={false}>
        <Composer disabled={false} waiting={false} onSend={onSend} />
      </DemoProvider>,
    );
    await userEvent.type(screen.getByRole("textbox", { name: "Message the tutor" }), "Why?");
    await userEvent.click(screen.getByRole("button", { name: "Send" }));
    expect(onSend).toHaveBeenCalledWith("Why?");
  });

  test.each([
    ["Export everything", <ExportPanel key="e" />],
    ["Delete memory", <ResetPanel key="r" onDone={vi.fn()} />],
    ["Delete account", <DeleteAccount key="d" onDeleted={vi.fn()} />],
  ])("%s is visible and disabled for a visitor", (name, panel) => {
    render(<DemoProvider isDemo>{panel}</DemoProvider>);
    const button = screen.getByRole("button", { name });
    expect(button).toBeDisabled();
    expect(button).toHaveAttribute("title", DEMO_WRITE_TOOLTIP);
  });

  test("Export everything is enabled for a learner", () => {
    render(
      <DemoProvider isDemo={false}>
        <ExportPanel />
      </DemoProvider>,
    );
    expect(screen.getByRole("button", { name: "Export everything" })).toBeEnabled();
  });
});
