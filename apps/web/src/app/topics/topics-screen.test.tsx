import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, test, vi } from "vitest";

import type { Result, TopicList, TopicListItem } from "@/lib/api";

vi.mock("next/navigation", () => ({
  useRouter: () => ({ replace: vi.fn() }),
  useSearchParams: () => new URLSearchParams(),
  usePathname: () => "/topics",
}));

const fake = vi.hoisted(() => ({
  instance: vi.fn(),
  status: vi.fn(),
  reviewSummary: vi.fn(),
  usage: vi.fn(),
  me: vi.fn(),
  topics: vi.fn(),
  signOut: vi.fn(),
}));
vi.mock("@/lib/api", async (original) => ({
  ...(await original<typeof import("@/lib/api")>()),
  api: () => fake,
}));

import { TopicsScreen } from "./topics-screen";

const item = (over: Partial<TopicListItem>): TopicListItem => ({
  topic_id: "t1",
  concept_id: "c1",
  name: "Python",
  created_at: "2026-12-05T10:00:00Z",
  map_ready: true,
  counts: { learned: 2, fading: 0, learning: 0, unknown: 3, total: 5 },
  ...over,
});
const list = (items: TopicListItem[]): Result<TopicList> => ({
  ok: true,
  data: { items },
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
    data: {
      id: "1",
      email: "dana@example.test",
      email_confirmed: true,
      created_at: "x",
    },
  });
  fake.status.mockResolvedValue({
    ok: true,
    data: { breaker_open: false, resets_at: "2026-12-04T00:00:00Z" },
  });
});

describe("topics page", () => {
  test("lists a row per topic in the order given, each linking to its map", async () => {
    fake.topics.mockResolvedValue(
      list([
        item({ topic_id: "b", name: "Newer" }),
        item({ topic_id: "a", name: "Older" }),
      ]),
    );
    render(<TopicsScreen />);
    const links = await screen.findAllByRole("link", { name: /Newer|Older/ });
    expect(links.map((l) => l.getAttribute("href"))).toEqual([
      "/topics/b",
      "/topics/a",
    ]);
    const first = links[0] as HTMLElement;
    expect(within(first).getByRole("img")).toHaveAccessibleName(
      "Learned 2, Fading 0, Learning 0, Unknown 3",
    );
  });

  test("a topic whose map is not ready says so and has no bar", async () => {
    fake.topics.mockResolvedValue(list([item({ map_ready: false })]));
    render(<TopicsScreen />);
    expect(
      await screen.findByText("The map is still being built."),
    ).toBeInTheDocument();
    expect(screen.queryByRole("img")).toBeNull();
  });

  test("an empty list shows the empty state with a way to start a topic", async () => {
    fake.topics.mockResolvedValue(list([]));
    render(<TopicsScreen />);
    expect(
      await screen.findByText(
        "No topics yet. Start with one you want to learn.",
      ),
    ).toBeInTheDocument();
    expect(
      within(screen.getByRole("main")).getByRole("button", {
        name: "New topic",
      }),
    ).toBeInTheDocument();
  });

  test("a failed load says so and Try again asks once more", async () => {
    fake.topics.mockResolvedValueOnce({
      ok: false,
      code: "network_error",
      retryAfter: null,
      status: 0,
    });
    fake.topics.mockResolvedValueOnce(list([item({})]));
    render(<TopicsScreen />);
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Can't reach Synapse",
    );
    await userEvent.click(screen.getByRole("button", { name: "Try again" }));
    await waitFor(() =>
      expect(screen.getByRole("link", { name: /Python/ })).toBeInTheDocument(),
    );
    expect(screen.queryByRole("alert")).toBeNull();
  });
});
