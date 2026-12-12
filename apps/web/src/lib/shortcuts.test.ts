import { describe, expect, test } from "vitest";

import {
  CHORD_WINDOW_MS,
  type ChordState,
  type KeyInput,
  anyDialogOpen,
  isPaletteKey,
  routeFor,
  shortcutFor,
} from "./shortcuts";

const body = () => document.body;
const field = (tag: "input" | "textarea") => document.createElement(tag);

function press(over: Partial<KeyInput> & { key: string }, chord: ChordState = null, now = 0) {
  return shortcutFor(
    { ctrlKey: false, metaKey: false, altKey: false, target: body(), ...over },
    chord,
    now,
  );
}

describe("the palette key", () => {
  test("Ctrl+K and Cmd+K open the palette, in any case", () => {
    expect(isPaletteKey({ key: "k", ctrlKey: true, metaKey: false, altKey: false })).toBe(true);
    expect(isPaletteKey({ key: "K", ctrlKey: false, metaKey: true, altKey: false })).toBe(true);
  });
  test("a plain K, or K with Alt or Shift, does not", () => {
    expect(isPaletteKey({ key: "k", ctrlKey: false, metaKey: false, altKey: false })).toBe(false);
    expect(
      isPaletteKey({ key: "k", ctrlKey: true, metaKey: false, altKey: true, shiftKey: false }),
    ).toBe(false);
    expect(
      isPaletteKey({ key: "k", ctrlKey: true, metaKey: false, altKey: false, shiftKey: true }),
    ).toBe(false);
  });
});

describe("the global shortcuts", () => {
  test("? lists the shortcuts", () => {
    expect(press({ key: "?" }).action).toBe("show-shortcuts");
  });

  test("G then D, R or M goes to Dashboard, Review or Memory", () => {
    const after = (second: string) => {
      const first = press({ key: "g" }, null, 1000);
      return press({ key: second }, first.chord, 1200).action;
    };
    expect(after("d")).toBe("go-dashboard");
    expect(after("r")).toBe("go-review");
    expect(after("m")).toBe("go-memory");
    expect(after("D")).toBe("go-dashboard");
  });

  test("the chord ends after one key, so a later D alone does nothing", () => {
    const first = press({ key: "g" }, null, 0);
    const second = press({ key: "d" }, first.chord, 100);
    expect(second.action).toBe("go-dashboard");
    expect(second.chord).toBeNull();
    expect(press({ key: "d" }, second.chord, 200).action).toBeNull();
  });

  test("a chord that waits too long is dropped", () => {
    const first = press({ key: "g" }, null, 0);
    expect(press({ key: "d" }, first.chord, CHORD_WINDOW_MS + 1).action).toBeNull();
  });

  test("a second key that is not a route cancels the chord", () => {
    const first = press({ key: "g" }, null, 0);
    expect(press({ key: "x" }, first.chord, 50).action).toBeNull();
  });

  test("a bare letter that is not a shortcut does nothing", () => {
    expect(press({ key: "d" })).toEqual({ action: null, chord: null });
    expect(press({ key: "z" })).toEqual({ action: null, chord: null });
  });

  test("modifiers stop every shortcut", () => {
    expect(press({ key: "?", ctrlKey: true }).action).toBeNull();
    expect(press({ key: "g", metaKey: true }).chord).toBeNull();
    expect(press({ key: "g", altKey: true }).chord).toBeNull();
  });
});

describe("typing in a field", () => {
  test("does not fire a shortcut or start a chord", () => {
    for (const tag of ["input", "textarea"] as const) {
      const target = field(tag);
      expect(press({ key: "?", target }).action).toBeNull();
      expect(press({ key: "g", target }).chord).toBeNull();
    }
  });

  test("a chord started outside a field does not finish inside one", () => {
    const first = press({ key: "g" }, null, 0);
    expect(press({ key: "d", target: field("input") }, first.chord, 100).action).toBeNull();
  });

  test("the palette key still works while typing", () => {
    expect(isPaletteKey({ key: "k", ctrlKey: true, metaKey: false, altKey: false })).toBe(true);
  });
});

describe("anyDialogOpen", () => {
  const dialog = (state: "open" | "closed") => {
    const el = document.createElement("div");
    el.setAttribute("role", "dialog");
    el.setAttribute("data-state", state);
    return el;
  };

  test("is true only while a dialog is open", () => {
    const root = document.createElement("div");
    expect(anyDialogOpen(root)).toBe(false);
    root.append(dialog("closed"));
    expect(anyDialogOpen(root)).toBe(false);
    root.append(dialog("open"));
    expect(anyDialogOpen(root)).toBe(true);
  });
});

describe("routeFor", () => {
  test("gives the route of each chord action, and none for the help list", () => {
    expect(routeFor("go-dashboard")).toBe("/");
    expect(routeFor("go-review")).toBe("/review");
    expect(routeFor("go-memory")).toBe("/memory");
    expect(routeFor("show-shortcuts")).toBeNull();
  });
});
