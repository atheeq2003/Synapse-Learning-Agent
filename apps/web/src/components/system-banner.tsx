"use client";

import Link from "next/link";
import { useState } from "react";

import { useIsDemo } from "@/components/demo-context";
import { useInstance } from "@/hooks/use-instance";
import { useSystemBanner } from "@/hooks/use-system-banner";
import { type BannerKind, bannerText, isDismissible, pickBanner } from "@/lib/banner";
import { DEMO_SIGN_UP_TEXT } from "@/lib/demo";

/** The one system banner above the page. Plain text; the breaker and demo banners have no dismiss
 *  button. The demo banner carries the sign-up link. */
export function SystemBanner() {
  const instance = useInstance();
  const isDemo = useIsDemo();
  const { conditions, breakerResetsAt } = useSystemBanner(instance?.flags.budgets === true);
  const [dismissed, setDismissed] = useState<ReadonlySet<BannerKind>>(new Set());
  const kind = pickBanner(
    Object.fromEntries(
      Object.entries({ ...conditions, demo: isDemo }).filter(
        ([k]) => !dismissed.has(k as BannerKind),
      ),
    ),
  );
  if (kind === null) return null;
  return (
    <div role="status" className="flex items-center justify-between gap-4 border-b bg-muted px-6 py-2 text-sm">
      <p>{bannerText(kind, kind === "breaker" ? breakerResetsAt : null)}</p>
      {kind === "demo" && (
        <Link href="/sign-up" className="font-medium underline-offset-4 hover:underline">
          {DEMO_SIGN_UP_TEXT}
        </Link>
      )}
      {isDismissible(kind) && (
        <button
          type="button"
          className="underline-offset-4 hover:underline"
          onClick={() => setDismissed(new Set([...dismissed, kind]))}
        >
          Dismiss
        </button>
      )}
    </div>
  );
}
