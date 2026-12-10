import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, test, vi } from "vitest";

import type { MemoryItem, MemoryList, MemoryNote, Result } from "@/lib/api";

vi.mock("next/navigation", () => ({
  useRouter: () => ({ replace: vi.fn() }),
  useSearchParams: () => new URLSearchParams(),
  usePathname: () => "/memory",
}));

const fake = vi.hoisted(() => ({
  instance: vi.fn(),
  status: vi.fn(),
  reviewSummary: vi.fn(),
  usage: vi.fn(),
  me: vi.fn(),
  memory: vi.fn(),
  memoryNotes: vi.fn(),
  conceptScore: vi.fn(),
  deleteMemoryNote: vi.fn(),
  deleteMemoryNotes: vi.fn(),
  knowThis: vi.fn(),
  dontKnowThis: vi.fn(),
  dropVerification: vi.fn(),
  verification: vi.fn(),
  signOut: vi.fn(),
}));
vi.mock("@/lib/api", async (original) => ({
  ...(await original<typeof import("@/lib/api")>()),
  api: () => fake,
}));

import { EMPTY_TEXT, MemoryScreen } from "./memory-screen";

const item = (over: Partial<MemoryItem>): MemoryItem => ({
  concept_id: "c1",
  name: "Eigenvectors",
  topics: [{ topic_id: "t1", name: "Linear algebra" }],
  state: "learned",
  misconception: false,
  last_activity: "2026-12-06T10:00:00Z",
  notes: 2,
  ...over,
});
const list = (items: MemoryItem[], next: string | null = null): Result<MemoryList> => ({
  ok: true,
  data: { items, next_cursor: next },
});
const note = (over: Partial<MemoryNote>): MemoryNote => ({
  id: "n1",
  kind: "misconception",
  text: "Thought eigenvalues are always positive",
  created_at: "2026-12-05T10:00:00Z",
  ...over,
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
  fake.memoryNotes.mockResolvedValue({
    ok: true,
    data: {
      items: [
        note({ id: "n2", kind: "analogy_worked", text: "Arrows that only stretch" }),
        note({}),
      ],
    },
  });
});

async function expand(name: RegExp) {
  const user = userEvent.setup();
  await user.click(await screen.findByRole("button", { name }));
  return user;
}

describe("memory page", () => {
  test("shows the empty text when there is nothing yet", async () => {
    fake.memory.mockResolvedValue(list([]));
    render(<MemoryScreen />);
    expect(await screen.findByText(EMPTY_TEXT)).toBeInTheDocument();
  });

  test("rows show the concept, topics, the state the API sent and the last activity", async () => {
    fake.memory.mockResolvedValue(
      list([item({}), item({ concept_id: "c2", name: "Matrices", state: "unknown", topics: [] })]),
    );
    render(<MemoryScreen />);
    const rows = await screen.findAllByTestId("memory-row");
    expect(rows).toHaveLength(2);
    const [first, second] = rows as [HTMLElement, HTMLElement];
    expect(within(first).getByTestId("state-chip")).toHaveTextContent("Learned");
    expect(within(second).getByTestId("state-chip")).toHaveTextContent("Unknown");
    expect(within(first).getAllByText(/Linear algebra/).length).toBeGreaterThan(0);
    expect(within(second).getAllByText(/No topic/).length).toBeGreaterThan(0);
    expect(within(first).getByText("Dec 6, 2026", { selector: "time" })).toBeInTheDocument();
  });

  test("search sends the words and announces it", async () => {
    fake.memory.mockResolvedValue(list([item({})]));
    render(<MemoryScreen />);
    await screen.findAllByTestId("memory-row");
    const user = userEvent.setup();
    await user.type(screen.getByRole("searchbox", { name: "Search concepts" }), "eigen{Enter}");
    await waitFor(() =>
      expect(fake.memory).toHaveBeenLastCalledWith({ q: "eigen", cursor: undefined, limit: 20 }),
    );
    expect(screen.getByTestId("memory-status")).toHaveTextContent("Searching for eigen.");
  });

  test("a search with no match says so", async () => {
    fake.memory.mockResolvedValueOnce(list([item({})])).mockResolvedValue(list([]));
    render(<MemoryScreen />);
    await screen.findAllByTestId("memory-row");
    const user = userEvent.setup();
    await user.type(screen.getByRole("searchbox"), "zzz{Enter}");
    expect(await screen.findByText("No concepts match “zzz”.")).toBeInTheDocument();
  });

  test("pages move forward with the cursor and back again", async () => {
    fake.memory.mockImplementation(async ({ cursor }: { cursor?: string }) =>
      cursor === "p2"
        ? list([item({ concept_id: "c9", name: "Page two" })])
        : list([item({})], "p2"),
    );
    render(<MemoryScreen />);
    await screen.findByText("Eigenvectors");
    const user = userEvent.setup();
    expect(screen.getByRole("button", { name: "Previous page" })).toBeDisabled();
    await user.click(screen.getByRole("button", { name: "Next page" }));
    expect(await screen.findByText("Page two")).toBeInTheDocument();
    expect(fake.memory).toHaveBeenLastCalledWith({ q: undefined, cursor: "p2", limit: 20 });
    await user.click(screen.getByRole("button", { name: "Previous page" }));
    expect(await screen.findByText("Eigenvectors")).toBeInTheDocument();
  });

  test("a row's score opens a sheet that Escape closes, giving focus back", async () => {
    fake.memory.mockResolvedValue(list([item({ score: 0.84 })]));
    fake.conceptScore.mockResolvedValue({
      ok: true,
      data: {
        concept_id: "c1",
        state: "learned",
        score: 0.84,
        config_version: "1",
        misconception: false,
        events: [],
      },
    });
    render(<MemoryScreen />);
    const chip = await screen.findByRole("button", { name: /Learned 0\.84/ });
    chip.focus();
    await userEvent.keyboard("{Enter}");
    const sheet = await screen.findByRole("dialog", { name: "Eigenvectors" });
    expect(await within(sheet).findByTestId("score-value")).toHaveTextContent("0.84");
    await userEvent.keyboard("{Escape}");
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    await waitFor(() => expect(chip).toHaveFocus());
  });

  test("a row expands to its notes and collapses again", async () => {
    fake.memory.mockResolvedValue(list([item({})]));
    render(<MemoryScreen />);
    const user = await expand(/Eigenvectors/);
    const toggle = screen.getByRole("button", { name: /Eigenvectors/ });
    expect(toggle).toHaveAttribute("aria-expanded", "true");
    const notes = await screen.findByTestId("memory-notes");
    expect(within(notes).getAllByRole("listitem")).toHaveLength(2);
    expect(within(notes).getByText("Arrows that only stretch")).toBeInTheDocument();
    expect(within(notes).getByText(/An analogy that worked/)).toBeInTheDocument();
    expect(fake.memoryNotes).toHaveBeenCalledWith("c1");
    await user.click(toggle);
    expect(toggle).toHaveAttribute("aria-expanded", "false");
    expect(screen.queryByTestId("memory-notes")).not.toBeInTheDocument();
  });

  test("deleting a note removes it without a confirm and announces it", async () => {
    fake.memory.mockResolvedValue(list([item({})]));
    fake.deleteMemoryNote.mockResolvedValue({ ok: true, data: undefined });
    render(<MemoryScreen />);
    const user = await expand(/Eigenvectors/);
    await user.click(
      await screen.findByRole("button", { name: /Delete note: A misconception/ }),
    );
    expect(fake.deleteMemoryNote).toHaveBeenCalledWith("n1");
    await waitFor(() =>
      expect(screen.queryByText("Thought eigenvalues are always positive")).not.toBeInTheDocument(),
    );
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(screen.getByTestId("memory-status")).toHaveTextContent("Note deleted.");
    expect(screen.getByRole("button", { name: /Eigenvectors, 1 note/ })).toBeInTheDocument();
  });

  test("a failed delete keeps the note and shows the error", async () => {
    fake.memory.mockResolvedValue(list([item({})]));
    fake.deleteMemoryNote.mockResolvedValue({
      ok: false,
      code: "not_found",
      retryAfter: null,
      status: 404,
    });
    render(<MemoryScreen />);
    const user = await expand(/Eigenvectors/);
    await user.click(
      await screen.findByRole("button", { name: /Delete note: A misconception/ }),
    );
    expect(await screen.findByRole("alert")).toBeInTheDocument();
    expect(screen.getByText("Thought eigenvalues are always positive")).toBeInTheDocument();
  });

  test("delete all asks first, then deletes every note", async () => {
    fake.memory.mockResolvedValue(list([item({})]));
    fake.deleteMemoryNotes.mockResolvedValue({ ok: true, data: { deleted: 2 } });
    render(<MemoryScreen />);
    const user = await expand(/Eigenvectors/);
    await user.click(await screen.findByRole("button", { name: "Delete all notes" }));
    const dialog = await screen.findByRole("dialog");
    expect(within(dialog).queryByRole("textbox")).not.toBeInTheDocument();
    await user.click(within(dialog).getByRole("button", { name: "Cancel" }));
    expect(fake.deleteMemoryNotes).not.toHaveBeenCalled();
    await user.click(screen.getByRole("button", { name: "Delete all notes" }));
    await user.click(
      within(await screen.findByRole("dialog")).getByRole("button", { name: "Delete notes" }),
    );
    expect(fake.deleteMemoryNotes).toHaveBeenCalledWith("c1");
    expect(await screen.findByText("No notes on this concept.")).toBeInTheDocument();
    expect(screen.getByTestId("memory-status")).toHaveTextContent("2 notes deleted.");
  });

  test("I don't know this calls the map's route and reloads the list from the API", async () => {
    fake.memory
      .mockResolvedValueOnce(list([item({})]))
      .mockResolvedValue(list([item({ state: "unknown" })]));
    fake.dontKnowThis.mockResolvedValue({ ok: true, data: { state: "unknown" } });
    render(<MemoryScreen />);
    const user = await expand(/Eigenvectors/);
    await user.click(await screen.findByRole("button", { name: /I don.t know this/ }));
    expect(fake.dontKnowThis).toHaveBeenCalledWith("c1");
    await waitFor(() => expect(screen.getByTestId("state-chip")).toHaveTextContent("Unknown"));
    expect(screen.getByTestId("memory-status")).toHaveTextContent("Eigenvectors updated.");
  });

  test("I know this starts the map's verification", async () => {
    fake.memory.mockResolvedValue(list([item({ state: "unknown" })]));
    fake.knowThis.mockResolvedValue({
      ok: true,
      data: {
        id: "v1",
        concept_id: "c1",
        status: "preparing",
        chip: "Preparing questions",
        questions: [],
      },
    });
    render(<MemoryScreen />);
    const user = await expand(/Eigenvectors/);
    await user.click(await screen.findByRole("button", { name: /I know this/ }));
    expect(fake.knowThis).toHaveBeenCalledWith("c1");
    expect(await screen.findByText("Preparing questions")).toBeInTheDocument();
  });

  test("a load failure offers to try again", async () => {
    fake.memory
      .mockResolvedValueOnce({ ok: false, code: "internal_error", retryAfter: null, status: 500 })
      .mockResolvedValue(list([]));
    render(<MemoryScreen />);
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Try again" }));
    expect(await screen.findByText(EMPTY_TEXT)).toBeInTheDocument();
  });
});
