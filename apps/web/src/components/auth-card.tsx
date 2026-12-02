import Link from "next/link";
import type { ReactNode } from "react";

import { ThemeToggle } from "@/components/theme-toggle";

export function AuthCard({ title, children }: { title: string; children: ReactNode }) {
  return (
    <main className="relative flex min-h-dvh items-center justify-center bg-canvas p-4">
      <div className="absolute right-4 top-4">
        <ThemeToggle side="bottom" />
      </div>
      <div className="w-full max-w-sm space-y-6 rounded-lg border border-border bg-background p-6">
        <div className="space-y-1">
          <Link href="/" className="font-display text-sm text-muted-foreground">
            Synapse
          </Link>
          <h1 className="font-display text-display-sm">{title}</h1>
        </div>
        {children}
      </div>
    </main>
  );
}

/** A status line: an error is announced at once, a note politely. */
export function Notice({ kind = "note", children }: { kind?: "note" | "error"; children: ReactNode }) {
  return (
    <p
      role={kind === "error" ? "alert" : "status"}
      className={
        kind === "error"
          ? "rounded-md border border-destructive px-3 py-2 text-sm text-destructive"
          : "rounded-md bg-notice px-3 py-2 text-sm text-notice-foreground"
      }
    >
      {children}
    </p>
  );
}
