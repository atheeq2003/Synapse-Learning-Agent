import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, test, vi } from "vitest";

import type { Dashboard, Result, TopicList } from "@/lib/api";

const fake = vi.hoisted(() => ({
  topics: vi.fn(),
  dashboard: vi.fn(),
  agentAllowance: vi.fn(() => new Promise(() => {})),
  push: vi.fn(),
  openNewTopic: vi.fn(),
}));

vi.mock("next/navigation", () => ({
  useRouter: () => ({ push: fake.push }),
}));
vi.mock("@/components/new-topic-provider", () => ({
  useNewTopic: () => ({ openNewTopic: fake.openNewTopic, openNewTopicWith: vi.fn() }),
}));
vi.mock("@/lib/api", async (original) => ({
  ...(await original<typeof import("@/lib/api")>()),
  api: () => fake,
}));

import { ShortcutsProvider } from "./shortcuts-provider";

const ok = <T,>(data: T): Result<T> => ({ ok: true, data }) as Result<T>;

function renderApp() {
  render(
    <ShortcutsProvider>
      <label>
        Notes
        <input />
      </label>
    </ShortcutsProvider>,
  );
}

const palette = () => screen.queryByRole("combobox", { name: "Search topics, concepts and actions" });

beforeEach(() => {
  fake.push.mockReset();
  fake.openNewTopic.mockReset();
  fake.topics.mockResolvedValue(ok({ items: [] } as TopicList));
  fake.dashboard.mockResolvedValue(ok({ graph: [] } as unknown as Dashboard));
});

describe("shortcuts provider", () => {
  test("Ctrl+K opens the command palette", async () => {
    renderApp();
    await userEvent.keyboard("{Control>}k{/Control}");
    expect(await screen.findByRole("dialog", { name: "Command palette" })).toBeInTheDocument();
    expect(palette()).toBeInTheDocument();
  });

  test("Escape closes the palette", async () => {
    renderApp();
    await userEvent.keyboard("{Control>}k{/Control}");
    await screen.findByRole("dialog", { name: "Command palette" });
    await userEvent.keyboard("{Escape}");
    await waitFor(() => expect(palette()).not.toBeInTheDocument());
  });

  test("G then D, R or M goes to Dashboard, Review or Memory", async () => {
    renderApp();
    await userEvent.keyboard("gd");
    expect(fake.push).toHaveBeenLastCalledWith("/");
    await userEvent.keyboard("gr");
    expect(fake.push).toHaveBeenLastCalledWith("/review");
    await userEvent.keyboard("gm");
    expect(fake.push).toHaveBeenLastCalledWith("/memory");
  });

  test("a G followed by any other key goes nowhere", async () => {
    renderApp();
    await userEvent.keyboard("gx");
    expect(fake.push).not.toHaveBeenCalled();
  });

  test("the chord keys do nothing while the learner is typing in a field", async () => {
    renderApp();
    await userEvent.type(screen.getByLabelText("Notes"), "gd");
    expect(fake.push).not.toHaveBeenCalled();
  });

  test("? lists the shortcuts", async () => {
    renderApp();
    await userEvent.keyboard("?");
    const dialog = await screen.findByRole("dialog", { name: "Keyboard shortcuts" });
    expect(dialog).toHaveTextContent("Go to Dashboard");
    expect(dialog).toHaveTextContent("Go to Memory");
  });

  test("the keys stay quiet while a dialog is open, and Ctrl+K does not stack a second one", async () => {
    renderApp();
    await userEvent.keyboard("?");
    await screen.findByRole("dialog", { name: "Keyboard shortcuts" });

    await userEvent.keyboard("gd{Control>}k{/Control}");
    expect(fake.push).not.toHaveBeenCalled();
    expect(palette()).not.toBeInTheDocument();
  });

  test("the keys stay quiet while another dialog, such as New topic, is open", async () => {
    renderApp();
    // A dialog this provider does not own: the shortcuts must leave it alone.
    const other = document.createElement("div");
    other.setAttribute("role", "dialog");
    other.setAttribute("data-state", "open");
    document.body.append(other);
    try {
      await userEvent.keyboard("gd{Control>}k{/Control}");
      expect(fake.push).not.toHaveBeenCalled();
      expect(palette()).not.toBeInTheDocument();
    } finally {
      other.remove();
    }
  });

  test("choosing New topic in the palette opens the New topic dialog", async () => {
    renderApp();
    await userEvent.keyboard("{Control>}k{/Control}");
    await userEvent.click(await screen.findByText("New topic"));
    expect(fake.openNewTopic).toHaveBeenCalledTimes(1);
    await waitFor(() => expect(palette()).not.toBeInTheDocument());
  });

  test("choosing Keyboard shortcuts in the palette opens the list", async () => {
    renderApp();
    await userEvent.keyboard("{Control>}k{/Control}");
    await userEvent.click(await screen.findByText("Keyboard shortcuts"));
    expect(await screen.findByRole("dialog", { name: "Keyboard shortcuts" })).toBeInTheDocument();
    await waitFor(() => expect(palette()).not.toBeInTheDocument());
  });

  test("choosing a page in the palette navigates to it and closes the palette", async () => {
    renderApp();
    await userEvent.keyboard("{Control>}k{/Control}");
    await userEvent.click(await screen.findByText("Memory"));
    expect(fake.push).toHaveBeenCalledWith("/memory");
    await waitFor(() => expect(palette()).not.toBeInTheDocument());
  });
});
