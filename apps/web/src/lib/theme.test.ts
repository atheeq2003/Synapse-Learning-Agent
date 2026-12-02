import { afterEach, describe, expect, test, vi } from "vitest";

import { applyTheme, readTheme, resolveTheme, saveTheme, THEME_KEY, THEME_SCRIPT } from "./theme";

function matchMedia(dark: boolean) {
  vi.stubGlobal("matchMedia", () => ({ matches: dark, addEventListener() {}, removeEventListener() {} }));
}

afterEach(() => vi.unstubAllGlobals());

describe("theme persistence", () => {
  test("defaults to System", () => {
    expect(readTheme()).toBe("system");
  });

  test("keeps the choice in local storage", () => {
    saveTheme("dark");
    expect(window.localStorage.getItem(THEME_KEY)).toBe("dark");
    expect(readTheme()).toBe("dark");
  });

  test("ignores a value it does not know", () => {
    window.localStorage.setItem(THEME_KEY, "neon");
    expect(readTheme()).toBe("system");
  });

  test("falls back to System when storage is unavailable", () => {
    const broken = {
      getItem: () => {
        throw new Error("blocked");
      },
      setItem: () => {
        throw new Error("blocked");
      },
    };
    expect(readTheme(broken)).toBe("system");
    expect(() => saveTheme("dark", broken)).not.toThrow();
    expect(readTheme(undefined)).toBe("system");
  });
});

describe("applying a theme", () => {
  test("Dark and Light apply at once", () => {
    matchMedia(false);
    applyTheme("dark");
    expect(document.documentElement).toHaveClass("dark");
    applyTheme("light");
    expect(document.documentElement).not.toHaveClass("dark");
  });

  test("System follows the operating system", () => {
    matchMedia(true);
    applyTheme("system");
    expect(document.documentElement).toHaveClass("dark");
    expect(resolveTheme("system", false)).toBe("light");
  });

  test("the inline script applies the saved theme before paint", () => {
    matchMedia(false);
    window.localStorage.setItem(THEME_KEY, "dark");
    new Function(THEME_SCRIPT)();
    expect(document.documentElement).toHaveClass("dark");
  });

  test("the inline script treats an unknown value as System", () => {
    matchMedia(true);
    window.localStorage.setItem(THEME_KEY, "neon");
    new Function(THEME_SCRIPT)();
    expect(document.documentElement).toHaveClass("dark");
  });
});
