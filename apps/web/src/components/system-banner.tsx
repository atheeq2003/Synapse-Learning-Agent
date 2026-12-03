"use client";

import { useState } from "react";

import { useInstance } from "@/hooks/use-instance";
import { useSystemBanner } from "@/hooks/use-system-banner";
import { type BannerKind, bannerText, isDismissible, pickBanner } from "@/lib/banner";

/** The one system banner above the page. Plain text; the breaker banner has no dismiss button. */
export function SystemBanner() {
  const instance = useInstance();
  const { conditions, breakerResetsAt } = useSystemBanner(instance?.flags.budgets === true);
  const [dismissed, setDismissed] = useState<ReadonlySet<BannerKind>>(new Set());
  const kind = pickBanner(
    Object.fromEntries(Object.entries(conditions).filter(([k]) => !dismissed.has(k as BannerKind))),
  );
  if (kind === null) return null;
  return (
    <div role="status" className="flex items-center justify-between gap-4 border-b bg-muted px-6 py-2 text-sm">
      <p>{bannerText(kind, kind === "breaker" ? breakerResetsAt : null)}</p>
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
