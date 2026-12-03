"use client";

import type { ReactNode } from "react";

import { AppRail } from "@/components/app-rail";
import { SystemBanner } from "@/components/system-banner";

/** The signed-in frame: app rail (bottom bar on small screens) around the page. */
export function AppShell({
  email,
  onSignedOut,
  children,
}: {
  email: string;
  onSignedOut: () => void;
  children: ReactNode;
}) {
  return (
    <div className="min-h-dvh bg-canvas md:pl-app-rail-width">
      <AppRail email={email} onSignedOut={onSignedOut} />
      <SystemBanner />
      <main className="p-6 pb-20 md:pb-6">{children}</main>
    </div>
  );
}
