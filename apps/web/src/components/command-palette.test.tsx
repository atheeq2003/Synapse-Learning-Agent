import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, test, vi } from "vitest";

import type { Dashboard, GraphCluster, Result, TopicList, TopicListItem } from "@/lib/api";

const fake = vi.hoisted(() => ({
  topics: vi.fn(),
  dashboard: vi.fn(),
  agentAllowance: vi.fn(),
}));
vi.mock("@/lib/api", async (original) => ({
  ...(await original<typeof import("@/lib/api")>()),
  api: () => fake,
}));

import { CommandPalette } from "./command-palette";

const ok = <T,>(data: T): Result<T> => ({ ok: true, data }) as Result<T>;
const failure = (status = 500): Result<never> => ({
  ok: false,
  code: "server",
  retryAfter: null,
  status,
}) as Result<never>;

const topic = (topic_id: string, name: string) => ({ topic_id, name }) as TopicListItem;
const cluster = (topic_id: string, name: string, concepts: { concept_id: string; name: string }[]) =>
  ({ topic_id, name, concepts }) as GraphCluster;

function renderPalette() {
  const onRun = vi.fn();
  const onOpenChange = vi.fn();
  render(<CommandPalette open onOpenChange={onOpenChange} onRun={onRun} />);
  return { onRun, onOpenChange };
}

const search = () => screen.getByRole("combobox", { name: "Search topics, concepts and actions" });

beforeEach(() => {
  fake.topics.mockReset();
  fake.dashboard.mockReset();
  fake.agentAllowance.mockReset();
  fake.topics.mockResolvedValue(ok({ items: [topic("t1", "RNN")] } as TopicList));
  fake.dashboard.mockResolvedValue(
    ok({ graph: [cluster("t1", "Neural nets", [{ concept_id: "c1", name: "Backprop" }])] } as Dashboard),
  );
  fake.agentAllowance.mockResolvedValue(
    ok({ available: false, runs_left: 10, max_runs: 10, resets_at: "2027-01-01T00:00:00Z" }),
  );
});

describe("command palette", () => {
  test("lists Ask Synapse only where the ask box is shown", async () => {
    renderPalette();
    await screen.findByText("Backprop");
    expect(screen.queryByRole("option", { name: /Ask Synapse/ })).toBeNull();
  });

  test("lists Ask Synapse for a learner who may start runs", async () => {
    fake.agentAllowance.mockResolvedValue(
      ok({ available: true, runs_left: 3, max_runs: 10, resets_at: "2027-01-01T00:00:00Z" }),
    );
    renderPalette();
    expect(await screen.findByRole("option", { name: /Ask Synapse/ })).toBeInTheDocument();
  });

  test("lists the actions, then the topics and concepts once they load", async () => {
    renderPalette();
    expect(screen.getByRole("option", { name: /New topic/ })).toBeInTheDocument();
    expect(await screen.findByText("Backprop")).toBeInTheDocument();
    expect(screen.getByText("RNN")).toBeInTheDocument();
    expect(screen.getByText("Concepts")).toBeInTheDocument();
    expect(screen.getByText("Topics")).toBeInTheDocument();
  });

  test("filters the list as the learner types, and says so when nothing matches", async () => {
    renderPalette();
    await screen.findByText("Backprop");
    await userEvent.type(search(), "back");
    expect(screen.getAllByRole("option")).toHaveLength(1);
    expect(screen.getByText("Backprop")).toBeInTheDocument();

    await userEvent.clear(search());
    await userEvent.type(search(), "zzz");
    expect(screen.queryAllByRole("option")).toHaveLength(0);
    expect(screen.getByRole("status")).toHaveTextContent("No matches.");
    expect(search()).not.toHaveAttribute("aria-activedescendant");
  });

  test("arrow keys move the highlight and wrap, and Enter runs the highlighted item", async () => {
    const { onRun } = renderPalette();
    await screen.findByText("Backprop");

    // Actions come first, so ArrowUp from the top wraps to the last entry, the concept.
    await userEvent.type(search(), "{ArrowUp}");
    const options = screen.getAllByRole("option");
    expect(options[options.length - 1]).toHaveAttribute("aria-selected", "true");
    await userEvent.type(search(), "{Enter}");
    expect(onRun).toHaveBeenCalledWith(expect.objectContaining({ label: "Backprop" }));

    // From the last entry, ArrowDown wraps to the top and then moves to the second action.
    await userEvent.type(search(), "{ArrowDown}{ArrowDown}{Enter}");
    expect(onRun).toHaveBeenLastCalledWith(expect.objectContaining({ label: "Start reviews" }));
  });

  test("hovering highlights an entry and clicking runs it", async () => {
    const { onRun } = renderPalette();
    await screen.findByText("RNN");

    await userEvent.hover(screen.getByText("Start reviews"));
    expect(screen.getByRole("option", { name: /Start reviews/ })).toHaveAttribute(
      "aria-selected",
      "true",
    );

    await userEvent.click(screen.getByText("Memory"));
    expect(onRun).toHaveBeenCalledWith(expect.objectContaining({ label: "Memory" }));
  });

  test("keeps the actions and says so when topics and concepts cannot load", async () => {
    fake.topics.mockResolvedValue(failure());
    fake.dashboard.mockResolvedValue(failure());
    renderPalette();

    expect(await screen.findByText(/can't be loaded right now/)).toBeInTheDocument();
    expect(screen.getByText("New topic")).toBeInTheDocument();
    expect(screen.queryByText("RNN")).not.toBeInTheDocument();
  });

  test("still lists topics when only the dashboard fails, and reports the gap", async () => {
    fake.dashboard.mockResolvedValue(failure());
    renderPalette();

    expect(await screen.findByText("RNN")).toBeInTheDocument();
    expect(screen.getByText(/can't be loaded right now/)).toBeInTheDocument();
    expect(screen.queryByText("Backprop")).not.toBeInTheDocument();
  });

  test("Escape asks the dialog to close", async () => {
    const { onOpenChange } = renderPalette();
    await userEvent.keyboard("{Escape}");
    expect(onOpenChange).toHaveBeenCalledWith(false);
  });

  test("ignores the arrow and Enter keys while nothing is listed", async () => {
    const { onRun } = renderPalette();
    await screen.findByText("RNN");
    await userEvent.type(search(), "zzz{ArrowDown}{ArrowUp}{Enter}");
    expect(onRun).not.toHaveBeenCalled();
  });

  test("drops a late response when the palette has already closed", async () => {
    let release: (value: Result<TopicList>) => void = () => {};
    fake.topics.mockReturnValue(new Promise((resolve) => (release = resolve)));
    const { unmount } = render(
      <CommandPalette open onOpenChange={vi.fn()} onRun={vi.fn()} />,
    );
    unmount();
    release(ok({ items: [topic("t9", "Late")] } as TopicList));
    await Promise.resolve();
    await Promise.resolve();
    expect(screen.queryByText("Late")).not.toBeInTheDocument();
  });
});
