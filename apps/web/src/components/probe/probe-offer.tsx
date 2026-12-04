"use client";

import { Button } from "@/components/ui/button";
import type { ProbeOffer as Offer } from "@/lib/api";
import { offerText } from "@/lib/probe/probe";

/**
 * The frontier probe offer: a card floating over the bottom of the canvas. It reads "Preparing
 * your 60-second check…" until the API says at least 3 concepts have checked questions, then asks
 * "Take a 60-second check to skip what you already know?" with Start and Not now.
 */
export function ProbeOfferCard({
  status,
  starting,
  error,
  onStart,
  onDismiss,
}: {
  status: Offer["status"];
  starting: boolean;
  error: string | null;
  onStart: () => void;
  onDismiss: () => void;
}) {
  const text = offerText(status);
  if (text === null) return null;
  const ready = status === "ready";
  return (
    <section
      aria-label="60-second check"
      data-testid="probe-offer"
      data-status={status}
      className="absolute bottom-3 left-1/2 z-10 flex w-[min(28rem,calc(100%-1.5rem))] -translate-x-1/2 flex-col gap-3 rounded-lg border border-border bg-background p-4 shadow-lg"
    >
      <p role="status" aria-live="polite" className="text-sm font-medium">
        {text}
      </p>
      {error !== null && <p role="alert" className="text-sm text-destructive">{error}</p>}
      <div className="flex items-center justify-end gap-2">
        <Button type="button" variant="ghost" size="sm" onClick={onDismiss}>
          Not now
        </Button>
        {ready && (
          <Button type="button" size="sm" disabled={starting} onClick={onStart} data-testid="probe-start">
            {starting ? "Starting…" : "Start"}
          </Button>
        )}
      </div>
    </section>
  );
}
