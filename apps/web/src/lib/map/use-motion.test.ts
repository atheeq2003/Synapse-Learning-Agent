import { act, renderHook } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { useReducedMotion } from "@/lib/map/use-motion";

function mediaQuery(initial: boolean) {
  let matches = initial;
  const listeners = new Set<() => void>();
  window.matchMedia = ((query: string) => ({
    get matches() {
      return matches;
    },
    media: query,
    addEventListener: (_: string, fn: () => void) => listeners.add(fn),
    removeEventListener: (_: string, fn: () => void) => listeners.delete(fn),
  })) as unknown as typeof window.matchMedia;
  return (value: boolean) => {
    matches = value;
    listeners.forEach((fn) => fn());
  };
}

describe("useReducedMotion", () => {
  it("reads the system setting and follows a change", () => {
    const set = mediaQuery(true);
    const { result } = renderHook(() => useReducedMotion());
    expect(result.current).toBe(true);
    act(() => set(false));
    expect(result.current).toBe(false);
  });
});
