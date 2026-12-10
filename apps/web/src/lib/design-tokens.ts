// The Synapse design tokens (DESIGN.md), as data. `globals.css` holds the same values as CSS
// variables; a test keeps the two in step and checks the contrast of every light/dark pair.

export type ColorToken =
  | "canvas"
  | "background"
  | "foreground"
  | "muted"
  | "muted-foreground"
  | "border"
  | "primary"
  | "primary-foreground"
  | "path-glow"
  | "state-unknown"
  | "state-learning"
  | "state-learned"
  | "state-learned-text"
  | "state-fading"
  | "misconception"
  | "edge"
  | "notice"
  | "notice-foreground"
  | "destructive"
  | "destructive-foreground";

type Pair = { light: string; dark: string };

// Edge differs from the first draft of DESIGN.md (#B7BDCB / #3A4052): those reach only 1.9:1 and
// 1.7:1 against the background, short of the 3:1 the same file asks for.
export const colors: Record<ColorToken, Pair> = {
  canvas: { light: "#F4F5F8", dark: "#0E1017" },
  background: { light: "#FFFFFF", dark: "#161925" },
  foreground: { light: "#141722", dark: "#E7E9F0" },
  muted: { light: "#EEF0F4", dark: "#1E2231" },
  "muted-foreground": { light: "#5B6275", dark: "#9AA1B4" },
  border: { light: "#E1E4EB", dark: "#262A38" },
  primary: { light: "#4C3FD9", dark: "#9C93FF" },
  "primary-foreground": { light: "#FFFFFF", dark: "#0E1017" },
  "path-glow": { light: "#4C3FD933", dark: "#9C93FF40" },
  "state-unknown": { light: "#7A8496", dark: "#6F7A8E" },
  "state-learning": { light: "#2F7FD8", dark: "#5AA2F0" },
  "state-learned": { light: "#1C8F61", dark: "#3CCB8F" },
  // The learned green for small text: the one above is only 4.1:1 on a light background.
  "state-learned-text": { light: "#177A52", dark: "#3CCB8F" },
  "state-fading": { light: "#B8730C", dark: "#F0A935" },
  misconception: { light: "#C93A52", dark: "#FF6B81" },
  edge: { light: "#838BA0", dark: "#5F667D" },
  notice: { light: "#FFF6E0", dark: "#2A2414" },
  "notice-foreground": { light: "#5C4300", dark: "#F5D58A" },
  // shadcn's own token, not in DESIGN.md: errors use `destructive`, not misconception rose.
  destructive: { light: "#C42B2B", dark: "#FF7B7B" },
  "destructive-foreground": { light: "#FFFFFF", dark: "#0E1017" },
};

export const typography = {
  display: { fontFamily: "Space Grotesk", fontSize: "32px", fontWeight: "600", lineHeight: "1.15", letterSpacing: "-0.02em" },
  "display-sm": { fontFamily: "Space Grotesk", fontSize: "22px", fontWeight: "600", lineHeight: "1.25", letterSpacing: "-0.01em" },
  "node-label": { fontFamily: "Geist Sans", fontSize: "14px", fontWeight: "500", lineHeight: "1.3" },
  "node-label-root": { fontFamily: "Space Grotesk", fontSize: "18px", fontWeight: "600", lineHeight: "1.2" },
  "chat-body": { fontFamily: "Geist Sans", fontSize: "16px", fontWeight: "400", lineHeight: "1.65" },
  score: { fontFamily: "Geist Mono", fontSize: "14px", fontWeight: "500", lineHeight: "1.3" },
  code: { fontFamily: "Geist Mono", fontSize: "14px", fontWeight: "400", lineHeight: "1.55" },
} as const;

export const rounded = { sm: "6px", md: "8px", lg: "12px", xl: "16px", full: "9999px" } as const;

export const spacing = {
  "tutor-panel-width": "440px",
  "tutor-panel-width-wide": "520px",
  "chat-measure": "68ch",
  "node-gap-rank": "96px",
  "node-gap-sibling": "32px",
  "app-rail-width": "64px",
} as const;

/** WCAG 2.x contrast ratio of two opaque `#RRGGBB` colors. */
export function contrastRatio(a: string, b: string): number {
  const [x, y] = [luminance(a), luminance(b)];
  return (Math.max(x, y) + 0.05) / (Math.min(x, y) + 0.05);
}

function luminance(hex: string): number {
  const channel = (i: number): number => {
    const value = parseInt(hex.slice(i, i + 2), 16) / 255;
    return value <= 0.03928 ? value / 12.92 : ((value + 0.055) / 1.055) ** 2.4;
  };
  return 0.2126 * channel(1) + 0.7152 * channel(3) + 0.0722 * channel(5);
}
