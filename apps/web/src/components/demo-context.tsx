"use client";

import { createContext, type ReactNode, useContext } from "react";

import { DEMO_WRITE_TOOLTIP } from "@/lib/demo";

const DemoContext = createContext(false);

/** Marks the subtree as the read-only demo account's visitor. The app shell sets it once. */
export function DemoProvider({ isDemo, children }: { isDemo: boolean; children: ReactNode }) {
  return <DemoContext.Provider value={isDemo}>{children}</DemoContext.Provider>;
}

/** True for a visitor of the demo account: write controls stay visible and are disabled. */
export function useIsDemo(): boolean {
  return useContext(DemoContext);
}

/** The visible reason next to a disabled write control. A hover tooltip alone is not enough: a
 * keyboard or touch user cannot reach it. Renders nothing for a learner. */
export function DemoHint() {
  return useIsDemo() ? (
    <p className="text-sm text-muted-foreground">{DEMO_WRITE_TOOLTIP}</p>
  ) : null;
}
