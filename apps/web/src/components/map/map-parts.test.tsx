import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, test, vi } from "vitest";

import { conceptLabel } from "@/components/map/concept-node";
import { MapToolbar, toolbarText } from "@/components/map/map-toolbar";
import { INITIAL_STATE, type MapState } from "@/lib/map/reducer";

const nodes = (n: number) =>
  Array.from({ length: n }, (_, i) => ({ ref: `n${i}`, name: `N${i}`, description: "", depth: 1 }));
const state = (over: Partial<MapState>): MapState => ({ ...INITIAL_STATE, ...over });

describe("conceptLabel", () => {
  test("uses the Concept State Language", () => {
    const base = { name: "Derivatives", knowledge: "unknown" as const, incomplete: false, onPath: false, next: false };
    expect(conceptLabel(base)).toBe("Derivatives, Unknown");
    expect(conceptLabel({ ...base, knowledge: "learned" })).toBe("Derivatives, Learned");
    expect(conceptLabel({ ...base, incomplete: true })).toBe("Derivatives, Unknown, incomplete");
    expect(conceptLabel({ ...base, onPath: true, next: true })).toBe(
      "Derivatives, Unknown, on the learning path, next",
    );
  });
});

describe("toolbarText", () => {
  test("counts concepts while building", () => {
    expect(toolbarText(state({ nodes: nodes(14), source: "live" }))).toBe(
      "Building map · 14 concepts so far",
    );
    expect(toolbarText(state({ nodes: nodes(1), source: "live" }))).toBe("Building map · 1 concept so far");
  });

  test("a stored map has no Building label", () => {
    expect(toolbarText(state({ nodes: nodes(9), source: "snapshot" }))).toBe("9 concepts");
    expect(toolbarText(state({ nodes: nodes(9), status: "done", source: "live" }))).toBe("9 concepts");
  });

  test("a failed map says it stopped", () => {
    expect(toolbarText(state({ status: "failed", failure: "lease_lost" }))).toBe("The map stopped building.");
  });
});

describe("MapToolbar", () => {
  const render_ = (s: MapState, extra: Partial<Parameters<typeof MapToolbar>[0]> = {}) =>
    render(<MapToolbar state={s} connection="open" retrying={false} retryError={null} onRetry={() => undefined} reveal={false} onToggleReveal={() => undefined} view="map" onViewChange={() => undefined} {...extra} />);

  test("shows Reconnecting… only while building", () => {
    render_(state({ nodes: nodes(2), source: "live" }), { connection: "reconnecting" });
    expect(screen.getByRole("status")).toHaveTextContent("Reconnecting…");
  });

  test("the Map and List toggle reports the view it picks and marks the one shown", async () => {
    const onViewChange = vi.fn();
    const { unmount } = render_(state({ nodes: nodes(1), source: "live" }), { onViewChange });
    expect(screen.getByRole("button", { name: "Map" })).toHaveAttribute("aria-pressed", "true");
    await userEvent.click(screen.getByRole("button", { name: "List" }));
    expect(onViewChange).toHaveBeenCalledWith("list");
    unmount();
    render_(state({ nodes: nodes(1), source: "live" }), { view: "list" });
    expect(screen.getByRole("button", { name: "List" })).toHaveAttribute("aria-pressed", "true");
  });

  test("offers Retry after a failure and calls it", async () => {
    const onRetry = vi.fn();
    render_(state({ status: "failed", failure: "generation_failed" }), { onRetry });
    await userEvent.click(screen.getByRole("button", { name: "Retry" }));
    expect(onRetry).toHaveBeenCalledOnce();
  });

  test("hides Retry while the map builds, disables it while retrying and shows a retry error", () => {
    const { unmount } = render_(state({ nodes: nodes(1), source: "live" }));
    expect(screen.queryByRole("button", { name: "Retry" })).toBeNull();
    unmount();
    render_(state({ status: "failed", failure: "lease_lost" }), { retrying: true, retryError: "No." });
    expect(screen.getByRole("button", { name: "Retry" })).toBeDisabled();
    expect(screen.getByRole("alert")).toHaveTextContent("No.");
  });

  test("offers Reveal with the count of hidden Known concepts once the map is stored", async () => {
    const onToggleReveal = vi.fn();
    render_(state({ nodes: nodes(3), status: "done", knownHidden: 6 }), { onToggleReveal });
    await userEvent.click(screen.getByRole("button", { name: "6 known concepts hidden · Reveal" }));
    expect(onToggleReveal).toHaveBeenCalledOnce();
  });

  test("says shown and offers Hide while revealed, and one concept in the singular", () => {
    const { unmount } = render_(state({ nodes: nodes(3), status: "done", knownHidden: 1 }), { reveal: true });
    expect(screen.getByRole("button", { name: "1 known concept shown · Hide" })).toHaveAttribute("aria-pressed", "true");
    unmount();
    render_(state({ nodes: nodes(3), status: "done", knownHidden: 1 }));
    expect(screen.getByRole("button", { name: "1 known concept hidden · Reveal" })).toBeInTheDocument();
  });

  test("shows no Reveal when nothing is hidden or the map is still building", () => {
    const { unmount } = render_(state({ nodes: nodes(3), status: "done", knownHidden: 0 }));
    expect(screen.queryByRole("button", { name: /Reveal|Hide/ })).toBeNull();
    unmount();
    render_(state({ nodes: nodes(3), source: "live", knownHidden: 2 }));
    expect(screen.queryByRole("button", { name: /Reveal|Hide/ })).toBeNull();
  });
});
