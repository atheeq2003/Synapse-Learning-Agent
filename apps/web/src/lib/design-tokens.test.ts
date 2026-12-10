import { readFileSync } from "node:fs";
import path from "node:path";
import { describe, expect, test } from "vitest";

import { type ColorToken, colors, contrastRatio, rounded, spacing, typography } from "./design-tokens";

const THEMES = ["light", "dark"] as const;
const css = readFileSync(path.join(import.meta.dirname, "../app/globals.css"), "utf8");

function block(selector: string): string {
  const start = css.indexOf(`${selector} {`);
  return css.slice(start, css.indexOf("\n}", start));
}

// [text, surface]: text pairs need 4.5:1.
const TEXT: [ColorToken, ColorToken][] = [
  ["foreground", "background"],
  ["foreground", "canvas"],
  ["foreground", "muted"],
  ["muted-foreground", "background"],
  ["muted-foreground", "canvas"],
  ["muted-foreground", "muted"],
  ["primary", "background"],
  ["primary", "muted"],
  ["primary-foreground", "primary"],
  ["notice-foreground", "notice"],
  ["background", "foreground"], // the topic root node is inverted
  ["destructive", "background"],
  ["destructive-foreground", "destructive"],
  ["state-learned-text", "background"], // a score that went up
  ["misconception", "background"], // a score that went down
  ["background", "misconception"], // the misconception pill
];
// State colors, flags and edges are non-text UI: 3:1 against the surfaces they sit on.
const NON_TEXT: ColorToken[] = [
  "state-unknown",
  "state-learning",
  "state-learned",
  "state-fading",
  "misconception",
  "edge",
];

describe("contrast of every light and dark pair", () => {
  for (const theme of THEMES) {
    test.each(TEXT)(`${theme}: %s on %s is at least 4.5:1`, (text, surface) => {
      expect(contrastRatio(colors[text][theme], colors[surface][theme])).toBeGreaterThanOrEqual(4.5);
    });
    test.each(NON_TEXT)(`${theme}: %s is at least 3:1 on background and canvas`, (token) => {
      for (const surface of ["background", "canvas"] as const) {
        expect(contrastRatio(colors[token][theme], colors[surface][theme])).toBeGreaterThanOrEqual(3);
      }
    });
  }

  test("the ratio matches known values", () => {
    expect(contrastRatio("#000000", "#FFFFFF")).toBeCloseTo(21, 5);
    expect(contrastRatio("#777777", "#777777")).toBeCloseTo(1, 5);
  });
});

describe("globals.css holds the same tokens", () => {
  test.each(Object.keys(colors) as ColorToken[])("%s, light and dark", (token) => {
    expect(block(":root")).toContain(`--${token}: ${colors[token].light};`);
    expect(block(".dark")).toContain(`--${token}: ${colors[token].dark};`);
    expect(css).toContain(`--color-${token}: var(--${token});`);
  });

  test("rounded and spacing tokens are theme variables", () => {
    for (const [name, value] of Object.entries(rounded)) {
      expect(css).toContain(`--radius-${name}: ${value};`);
    }
    for (const [name, value] of Object.entries(spacing)) {
      expect(css).toContain(`--spacing-${name}: ${value};`);
    }
  });

  test("typography tokens are theme variables, weight included", () => {
    for (const [name, style] of Object.entries(typography)) {
      expect(css).toContain(`--text-${name}: ${style.fontSize};`);
      expect(css).toContain(`--text-${name}--line-height: ${style.lineHeight};`);
      expect(css).toContain(`--text-${name}--font-weight: ${style.fontWeight};`);
      if ("letterSpacing" in style) {
        expect(css).toContain(`--text-${name}--letter-spacing: ${style.letterSpacing};`);
      }
    }
  });

  test("field borders use the edge color, which clears 3:1", () => {
    expect(block(":root")).toContain("--input: var(--edge);");
  });

  test("makes no external font or network call", () => {
    expect(css).not.toMatch(/https?:\/\//);
  });
});
