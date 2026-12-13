import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, test, vi } from "vitest";

import { INITIAL_STATE, type MapState } from "@/lib/map/reducer";
import type { Connection } from "@/lib/map/stream";

const nav = vi.hoisted(() => ({ router: { replace: vi.fn() } }));
vi.mock("next/navigation", () => ({
  useRouter: () => nav.router,
  useParams: () => ({ topic: "topic-1" }),
}));

const fake = vi.hoisted(() => ({
  me: vi.fn(),
  retryMap: vi.fn(),
  status: vi.fn(),
  instance: vi.fn(),
  probeOffer: vi.fn(),
  startProbe: vi.fn(),
  probe: vi.fn(),
  dropProbe: vi.fn(),
  answerQuestion: vi.fn(),
  openThread: vi.fn(),
  getThread: vi.fn(),
  sendMessage: vi.fn(),
  refreshOffer: vi.fn(),
}));
vi.mock("@/lib/api", async (original) => ({
  ...(await original<typeof import("@/lib/api")>()),
  api: () => fake,
}));

const stream = vi.hoisted(() => ({
  value: undefined as unknown as { state: MapState; connection: Connection; restart: () => void },
}));
vi.mock("@/lib/map/stream", () => ({ useMapStream: () => stream.value }));
vi.mock("@/lib/map/use-motion", () => ({ useReducedMotion: () => false }));
vi.mock("@/components/map/map-canvas", () => ({
  MapCanvas: ({
    state,
    focus,
    onOpenRoot,
  }: {
    state: MapState;
    focus?: { ref: string } | null;
    onOpenRoot?: () => void;
  }) => (
    <div data-testid="canvas" data-focus={focus?.ref}>
      {state.nodes.length}
      <button onClick={onOpenRoot}>open root</button>
    </div>
  ),
}));
vi.mock("@/components/app-shell", () => ({
  AppShell: ({ children }: { children: React.ReactNode }) => <main>{children}</main>,
}));

import { TopicScreen } from "./topic-screen";

const node = (ref: string, depth = 1) => ({ ref, name: ref.toUpperCase(), description: "", depth });
const set = (state: Partial<MapState>, connection: Connection = "open", restart = vi.fn()) => {
  stream.value = { state: { ...INITIAL_STATE, ...state }, connection, restart };
  return restart;
};

beforeEach(() => {
  vi.resetAllMocks();
  fake.instance.mockResolvedValue({ ok: false, code: "unavailable", retryAfter: null, status: 503 });
  window.localStorage.clear();
  fake.me.mockResolvedValue({ ok: true, data: { id: "1", email: "a@b.test", email_confirmed: true, created_at: "x" } });
  fake.probeOffer.mockResolvedValue({ ok: true, data: { status: "preparing", ready_concepts: 0, probe: null } });
  // No refresh is offered unless a test says so.
  fake.refreshOffer.mockResolvedValue({ ok: true, data: { offer: null } });
  // A thread with one finished reply: opening the tutor streams nothing.
  fake.openThread.mockResolvedValue({
    ok: true,
    data: {
      id: "t1",
      concept_id: "c",
      messages: [{ id: "a1", role: "assistant", content: "Hello", status: "complete", error_code: null, created_at: "x" }],
    },
  });
});

describe("TopicScreen", () => {
  test("shows the topic root as the title, the toolbar and a path skeleton while building", async () => {
    set({ nodes: [node("root", 0), node("a")], source: "live" });
    render(<TopicScreen />);
    expect(await screen.findByRole("heading", { name: "ROOT" })).toBeInTheDocument();
    expect(screen.getByText("Building map · 2 concepts so far")).toBeInTheDocument();
    expect(screen.getByTestId("path-skeleton")).toBeInTheDocument();
    expect(screen.getByTestId("canvas")).toHaveTextContent("2");
  });

  test("drops the skeleton when the map is done and says Map ready", async () => {
    set({ nodes: [node("root", 0)], status: "done", source: "live" });
    render(<TopicScreen />);
    await screen.findByTestId("canvas");
    expect(screen.queryByTestId("path-skeleton")).toBeNull();
    await waitFor(() => expect(screen.getByTestId("map-live")).toHaveTextContent("Map ready."));
  });

  test("announces nodes in a batch", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    set({ nodes: [node("root", 0), node("a"), node("b")], source: "live" });
    render(<TopicScreen />);
    await screen.findByTestId("canvas");
    await act(async () => {
      await vi.advanceTimersByTimeAsync(2100);
    });
    expect(screen.getByTestId("map-live")).toHaveTextContent("3 concepts added");
    vi.useRealTimers();
  });

  test("Retry asks the API, then restarts the stream", async () => {
    const restart = set({ nodes: [node("root", 0)], status: "failed", failure: "generation_failed" });
    fake.retryMap.mockResolvedValue({ ok: true, data: {} });
    render(<TopicScreen />);
    await userEvent.click(await screen.findByRole("button", { name: "Retry" }));
    expect(fake.retryMap).toHaveBeenCalledWith("topic-1");
    await waitFor(() => expect(restart).toHaveBeenCalledOnce());
  });

  test("a refused retry shows its message and does not restart", async () => {
    const restart = set({ status: "failed", failure: "lease_lost" });
    fake.retryMap.mockResolvedValue({ ok: false, code: "breaker_open", retryAfter: null, status: 503 });
    render(<TopicScreen />);
    await userEvent.click(await screen.findByRole("button", { name: "Retry" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("spending limit");
    expect(restart).not.toHaveBeenCalled();
  });

  test("a topic the server refuses shows a way back", async () => {
    set({}, "unavailable");
    render(<TopicScreen />);
    expect(await screen.findByRole("alert")).toHaveTextContent("could not be opened");
    expect(screen.getByRole("link", { name: /dashboard/i })).toHaveAttribute("href", "/");
  });

  describe("the personal map", () => {
    const stored = (over: Partial<MapState> = {}) =>
      set({
        status: "done",
        source: "snapshot",
        nodes: [node("root", 0), node("a"), node("b"), node("k")],
        knowledge: {
          root: { conceptId: "00000000-0000-4000-8000-000000000001", state: "unknown", visible: true, revealable: false },
          a: { conceptId: "00000000-0000-4000-8000-000000000002", state: "unknown", visible: true, revealable: false },
          b: { conceptId: "00000000-0000-4000-8000-000000000003", state: "unknown", visible: true, revealable: false },
          k: { conceptId: "00000000-0000-4000-8000-000000000005", state: "learned", visible: false, revealable: true },
        },
        path: ["a", "b"],
        knownHidden: 1,
        ...over,
      });

    test("shows the path rail with Start here and hides the Known concept", async () => {
      stored();
      render(<TopicScreen />);
      const chips = await screen.findAllByTestId("path-chip");
      expect(chips.map((chip) => chip.textContent)).toEqual(["A", "B"]);
      expect(screen.getByText("Start here")).toBeInTheDocument();
      expect(screen.getByTestId("canvas")).toHaveTextContent("3"); // root, a, b: k is hidden
      expect(screen.queryByTestId("path-skeleton")).toBeNull();
    });

    test("a chip click pans the canvas to its node", async () => {
      stored();
      render(<TopicScreen />);
      await userEvent.click(await screen.findByRole("button", { name: /B, step 2 of 2/ }));
      expect(screen.getByTestId("canvas")).toHaveAttribute("data-focus", "b");
    });

    test("a chip click opens the tutor, Esc closes it and the chip gets focus back", async () => {
      stored();
      render(<TopicScreen />);
      const chip = await screen.findByRole("button", { name: /B, step 2 of 2/ });
      await userEvent.click(chip);
      const panel = await screen.findByTestId("tutor-panel");
      expect(panel).toHaveFocus();
      expect(fake.openThread).toHaveBeenCalledWith("00000000-0000-4000-8000-000000000003");
      await userEvent.keyboard("{Escape}");
      expect(screen.queryByTestId("tutor-panel")).toBeNull();
      expect(chip).toHaveFocus();
    });

    test("Reveal shows the hidden concept again, and the choice is remembered for this topic", async () => {
      stored();
      const first = render(<TopicScreen />);
      await userEvent.click(await screen.findByRole("button", { name: "1 known concept hidden · Reveal" }));
      expect(screen.getByTestId("canvas")).toHaveTextContent("4");
      expect(screen.getByRole("button", { name: "1 known concept shown · Hide" })).toBeInTheDocument();
      expect(window.localStorage.getItem("synapse:reveal-known:topic-1")).toBe("1");
      first.unmount();
      render(<TopicScreen />);
      expect(await screen.findByRole("button", { name: "1 known concept shown · Hide" })).toBeInTheDocument();
    });

    test("with an empty path it says Everything known and starts at the topic", async () => {
      stored({ path: [] });
      render(<TopicScreen />);
      expect(await screen.findByText("Everything known")).toBeInTheDocument();
      expect(screen.queryByTestId("path-rail")).toBeNull();
      await userEvent.click(screen.getByRole("button", { name: "Start ROOT" }));
      expect(screen.getByTestId("canvas")).toHaveAttribute("data-focus", "root");
      await userEvent.click(screen.getByRole("button", { name: "Reveal known concepts" }));
      expect(screen.getByTestId("canvas")).toHaveTextContent("4");
    });

    test("the root opens a topic summary with the path length and counts", async () => {
      stored();
      render(<TopicScreen />);
      await userEvent.click(await screen.findByRole("button", { name: "open root" }));
      const summary = await screen.findByTestId("topic-summary");
      expect(summary).toHaveTextContent("Path length");
      expect(summary).toHaveTextContent("2 concepts");
      expect(summary).toHaveTextContent("Known1");
    });

    test("no rail and no Everything known while the map is still building", async () => {
      set({ nodes: [node("root", 0), node("a")], source: "live" });
      render(<TopicScreen />);
      await screen.findByTestId("canvas");
      expect(screen.queryByTestId("path-rail")).toBeNull();
      expect(screen.queryByText("Everything known")).toBeNull();
    });
  });

  describe("the 60-second check", () => {
    const stored = () => set({ nodes: [node("root", 0), node("a")], path: ["a"], status: "done", source: "snapshot" });
    const started = {
      id: "p1",
      topic_id: "topic-1",
      status: "active",
      items: [
        {
          concept_id: "c-a",
          outcome: "pending",
          question: { id: "q-a", level: "apply", kind: "mcq", stem: "Pick one?", options: ["one", "two"] },
          inferred_concept_ids: [],
          opened_concept_ids: [],
        },
      ],
    };

    test("says it is preparing until the API says ready, with no Start", async () => {
      stored();
      render(<TopicScreen />);
      expect(await screen.findByText("Preparing your 60-second check…")).toBeInTheDocument();
      expect(screen.queryByRole("button", { name: "Start" })).not.toBeInTheDocument();
    });

    test("is not offered while the map is still building", async () => {
      set({ nodes: [node("root", 0)], source: "live" });
      render(<TopicScreen />);
      await screen.findByRole("heading", { name: "ROOT" });
      expect(fake.probeOffer).not.toHaveBeenCalled();
      expect(screen.queryByTestId("probe-offer")).not.toBeInTheDocument();
    });

    test("Start opens the check and Not now hides the card", async () => {
      const user = userEvent.setup();
      fake.probeOffer.mockResolvedValue({ ok: true, data: { status: "ready", ready_concepts: 4, probe: null } });
      fake.startProbe.mockResolvedValue({ ok: true, data: started });
      stored();
      render(<TopicScreen />);
      expect(await screen.findByText("Take a 60-second check to skip what you already know?")).toBeInTheDocument();
      await user.click(screen.getByRole("button", { name: "Start" }));
      expect(await screen.findByText("Pick one?")).toBeInTheDocument();
      expect(screen.queryByTestId("probe-offer")).not.toBeInTheDocument();
    });

    test("Not now removes the card without starting anything", async () => {
      const user = userEvent.setup();
      fake.probeOffer.mockResolvedValue({ ok: true, data: { status: "ready", ready_concepts: 4, probe: null } });
      stored();
      render(<TopicScreen />);
      await user.click(await screen.findByRole("button", { name: "Not now" }));
      expect(screen.queryByTestId("probe-offer")).not.toBeInTheDocument();
      expect(fake.startProbe).not.toHaveBeenCalled();
    });

    test("a check left open resumes", async () => {
      fake.probeOffer.mockResolvedValue({ ok: true, data: { status: "active", ready_concepts: 0, probe: started } });
      stored();
      render(<TopicScreen />);
      expect(await screen.findByText("Pick one?")).toBeInTheDocument();
    });

    test("a start the API refuses says so and asks again", async () => {
      const user = userEvent.setup();
      fake.probeOffer.mockResolvedValue({ ok: true, data: { status: "ready", ready_concepts: 3, probe: null } });
      fake.startProbe.mockResolvedValue({ ok: false, code: "probe_not_ready", retryAfter: null, status: 409 });
      stored();
      render(<TopicScreen />);
      await user.click(await screen.findByRole("button", { name: "Start" }));
      expect(await screen.findByRole("alert")).toHaveTextContent("not ready yet");
      await waitFor(() => expect(fake.probeOffer).toHaveBeenCalledTimes(2));
    });
  });
});

describe("the map or list view", () => {
  // The width stub is undone after every test, a failing assertion included.
  const originalMatchMedia = window.matchMedia;
  afterEach(() => {
    window.matchMedia = originalMatchMedia;
  });
  const withWidth = (narrow: boolean) => {
    window.matchMedia = ((query: string) => ({
      matches: narrow && query === "(max-width: 767px)",
      media: query,
      onchange: null,
      addEventListener: () => undefined,
      removeEventListener: () => undefined,
      addListener: () => undefined,
      removeListener: () => undefined,
      dispatchEvent: () => false,
    })) as unknown as typeof window.matchMedia;
  };
  const doneMap = () =>
    set({ nodes: [node("root", 0), node("a")], path: ["a"], status: "done", source: "live" });

  test("a screen under 768 px opens the list", async () => {
    withWidth(true);
    doneMap();
    render(<TopicScreen />);
    expect(await screen.findByTestId("map-list")).toBeInTheDocument();
    expect(screen.queryByTestId("canvas")).toBeNull();
    expect(screen.getByRole("button", { name: "List" })).toHaveAttribute("aria-pressed", "true");
  });

  test("a wider screen opens the canvas, and L switches the view and moves focus to the toggle", async () => {
    withWidth(false);
    doneMap();
    render(<TopicScreen />);
    await screen.findByTestId("canvas");
    await userEvent.keyboard("l");
    expect(screen.getByTestId("map-list")).toBeInTheDocument();
    expect(screen.queryByTestId("canvas")).toBeNull();
    expect(screen.getByTestId("map-view-list")).toHaveFocus();
    await userEvent.keyboard("L");
    expect(screen.getByTestId("canvas")).toBeInTheDocument();
    expect(screen.getByTestId("map-view-map")).toHaveFocus();
  });

  test("L does nothing while typing in a field", async () => {
    withWidth(false);
    doneMap();
    render(<TopicScreen />);
    await screen.findByTestId("canvas");
    const field = document.createElement("input");
    document.body.appendChild(field);
    try {
      field.focus();
      await userEvent.keyboard("l");
      expect(screen.getByTestId("canvas")).toBeInTheDocument();
    } finally {
      field.remove();
    }
  });
});
