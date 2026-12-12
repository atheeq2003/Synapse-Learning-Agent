"use client";

import Link from "next/link";
import { useEffect, useState } from "react";

import { SignedInPage } from "@/components/signed-in-page";
import { ThemeToggle } from "@/components/theme-toggle";
import { useInstance } from "@/hooks/use-instance";
import { api } from "@/lib/api";
import { usageLine } from "@/lib/usage";

/** `/settings`: the list of settings pages and, where the instance runs budgets, the usage line. */
export function SettingsScreen() {
  const instance = useInstance();
  const line = useUsageLine(instance?.flags.budgets === true);
  return (
    <SignedInPage>
      <h1 className="font-display text-display">Settings</h1>
      {line !== null && (
        <section aria-labelledby="usage-heading" className="mt-6">
          <h2 id="usage-heading" className="text-sm font-medium text-muted-foreground">
            Usage
          </h2>
          <p className="mt-1">{line}</p>
        </section>
      )}
      <ul className="mt-6 space-y-2">
        <li>
          <Link href="/settings/sessions" className="text-primary underline-offset-4 hover:underline">
            Sessions
          </Link>
        </li>
        {instance?.flags.reminders === true ? (
          <li>
            <Link href="/settings/reminders" className="text-primary underline-offset-4 hover:underline">
              Reminders
            </Link>
          </li>
        ) : null}
        <li>
          <Link href="/settings/access-log" className="text-primary underline-offset-4 hover:underline">
            Access log
          </Link>
        </li>
        {instance?.flags.byo_keys === true ? (
          <li>
            <Link href="/settings/llm-key" className="text-primary underline-offset-4 hover:underline">
              LLM key
            </Link>
          </li>
        ) : null}
        <li>
          <Link href="/settings/delete-account" className="text-primary underline-offset-4 hover:underline">
            Delete account
          </Link>
        </li>
      </ul>
      <section aria-labelledby="appearance-heading" className="mt-8">
        <h2 id="appearance-heading" className="text-sm font-medium text-muted-foreground">
          Appearance
        </h2>
        <div className="mt-2 flex items-center gap-3">
          <span>Theme</span>
          <ThemeToggle side="bottom" />
        </div>
      </section>
    </SignedInPage>
  );
}

/** The usage sentence, or null while it loads, when budgets are off, or when it cannot be read. */
function useUsageLine(enabled: boolean): string | null {
  const [line, setLine] = useState<string | null>(null);
  useEffect(() => {
    if (!enabled) return;
    let live = true;
    void api()
      .usage()
      .then((result) => {
        if (!live || !result.ok || result.data.limit_micro_usd === null) return;
        setLine(usageLine({ ...result.data, limit_micro_usd: result.data.limit_micro_usd }));
      });
    return () => {
      live = false;
    };
  }, [enabled]);
  return line;
}
