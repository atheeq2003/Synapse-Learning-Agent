import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, test, vi } from "vitest";

import { INITIAL_STATE, type MapState } from "@/lib/map/reducer";
import type { Connection } from "@/lib/map/stream";

const nav = vi.hoisted(() => ({ router: { replace: vi.fn() } }));
vi.mock("next/navigation", () => ({
  useRouter: () => nav.router,
  useParams: () => ({ topic: "topic-1" }),
}));

const fake = vi.hoisted(() => ({ me: vi.fn(), retryMap: vi.fn(), status: vi.fn(), instance: vi.fn() }));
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
  MapCanvas: ({ state }: { state: MapState }) => <div data-testid="canvas">{state.nodes.length}</div>,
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
  fake.me.mockResolvedValue({ ok: true, data: { id: "1", email: "a@b.test", email_confirmed: true, created_at: "x" } });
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
});
