"use client";

import type { ReactNode } from "react";

import { AppRail } from "@/components/app-rail";
import { DemoProvider } from "@/components/demo-context";
import { NewTopicProvider } from "@/components/new-topic-provider";
import { ShortcutsProvider } from "@/components/shortcuts-provider";
import { ToastHost } from "@/components/toast-host";
import { SystemBanner } from "@/components/system-banner";

/** The signed-in frame: app rail (bottom bar on small screens) around the page. */
export function AppShell({
  email,
  emailConfirmed,
  isDemo = false,
  onSignedOut,
  children,
}: {
  email: string;
  emailConfirmed: boolean;
  /** A visitor of the read-only demo account. */
  isDemo?: boolean;
  onSignedOut: () => void;
  children: ReactNode;
}) {
  return (
    <DemoProvider isDemo={isDemo}>
    <NewTopicProvider email={email} emailConfirmed={emailConfirmed}>
      <ShortcutsProvider>
        <div className="min-h-dvh bg-canvas md:pl-app-rail-width">
          <AppRail email={email} onSignedOut={onSignedOut} />
          <SystemBanner />
          <ToastHost />
          <main className="p-6 pb-20 md:pb-6">{children}</main>
        </div>
      </ShortcutsProvider>
    </NewTopicProvider>
    </DemoProvider>
  );
}
