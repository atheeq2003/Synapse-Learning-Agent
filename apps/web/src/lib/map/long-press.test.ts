import { afterEach, beforeEach, describe, expect, test, vi } from "vitest";

import { LONG_PRESS_MS, type Press, createLongPress } from "@/lib/map/long-press";

const press: Press = { ref: "a", clientX: 100, clientY: 100 };

describe("createLongPress", () => {
  beforeEach(() => vi.useFakeTimers());
  afterEach(() => vi.useRealTimers());

  test("fires once the touch has held for the delay", () => {
    const onFire = vi.fn();
    const lp = createLongPress();
    lp.start(press, onFire);
    vi.advanceTimersByTime(LONG_PRESS_MS - 1);
    expect(onFire).not.toHaveBeenCalled();
    vi.advanceTimersByTime(1);
    expect(onFire).toHaveBeenCalledWith(press);
    expect(lp.release()).toBe(true);
  });

  test("a release before the delay does not fire, and reports so", () => {
    const onFire = vi.fn();
    const lp = createLongPress();
    lp.start(press, onFire);
    vi.advanceTimersByTime(100);
    expect(lp.release()).toBe(false);
    vi.advanceTimersByTime(LONG_PRESS_MS);
    expect(onFire).not.toHaveBeenCalled();
  });

  test("moving beyond the slop cancels the press (it is a pan)", () => {
    const onFire = vi.fn();
    const lp = createLongPress();
    lp.start(press, onFire);
    lp.move(104, 103); // within 10 px
    vi.advanceTimersByTime(100);
    lp.move(130, 100); // beyond it
    vi.advanceTimersByTime(LONG_PRESS_MS);
    expect(onFire).not.toHaveBeenCalled();
  });

  test("cancel stops a pending press and clears a fired one", () => {
    const onFire = vi.fn();
    const lp = createLongPress();
    lp.start(press, onFire);
    lp.cancel();
    vi.advanceTimersByTime(LONG_PRESS_MS);
    expect(onFire).not.toHaveBeenCalled();
    lp.start(press, onFire);
    vi.advanceTimersByTime(LONG_PRESS_MS);
    lp.cancel();
    expect(lp.release()).toBe(false);
  });

  test("a new touch replaces an earlier one", () => {
    const onFire = vi.fn();
    const lp = createLongPress();
    lp.start(press, onFire);
    lp.start({ ref: "b", clientX: 5, clientY: 5 }, onFire);
    vi.advanceTimersByTime(LONG_PRESS_MS);
    expect(onFire).toHaveBeenCalledOnce();
    expect(onFire).toHaveBeenCalledWith({ ref: "b", clientX: 5, clientY: 5 });
  });
});
