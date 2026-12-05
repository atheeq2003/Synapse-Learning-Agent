"use client";

import { useEffect, useSyncExternalStore } from "react";

import { dismissToast, getToasts, subscribeToasts, type ToastItem } from "@/lib/toast";

export const TOAST_LIFETIME_MS = 8000;

function ToastCard({ toast }: { toast: ToastItem }) {
  useEffect(() => {
    const timer = window.setTimeout(() => dismissToast(toast.id), TOAST_LIFETIME_MS);
    return () => window.clearTimeout(timer);
  }, [toast.id]);

  return (
    <div
      role="status"
      className="pointer-events-auto flex items-start gap-3 rounded-lg border border-border bg-popover p-3 text-sm text-popover-foreground shadow-lg"
    >
      <div className="flex-1">
        <p>{toast.message}</p>
        {toast.actions.length > 0 ? (
          <p className="mt-1 text-muted-foreground">{toast.actions.join(" · ")}</p>
        ) : null}
      </div>
      <button
        type="button"
        aria-label="Dismiss"
        className="rounded px-1 text-muted-foreground hover:text-foreground focus-visible:outline-2 focus-visible:outline-ring"
        onClick={() => dismissToast(toast.id)}
      >
        ×
      </button>
    </div>
  );
}

/** The one place toasts appear: a polite live region, at most three at a time. */
export function ToastHost() {
  const toasts = useSyncExternalStore(subscribeToasts, getToasts, getToasts);
  return (
    <div
      role="region"
      aria-live="polite"
      aria-label="Notifications"
      className="pointer-events-none fixed bottom-20 right-4 z-50 flex w-80 max-w-[calc(100vw-2rem)] flex-col gap-2 md:bottom-4"
    >
      {toasts.map((toast) => (
        <ToastCard key={toast.id} toast={toast} />
      ))}
    </div>
  );
}
