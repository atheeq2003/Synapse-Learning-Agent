"use client";

import { useEffect, useState } from "react";

import { DemoHint, useIsDemo } from "@/components/demo-context";
import { Button } from "@/components/ui/button";
import { DEMO_WRITE_TOOLTIP } from "@/lib/demo";
import { api, type ExportStatus, exportDownloadUrl } from "@/lib/api";
import { failureText } from "@/lib/messages";

/** How often a preparing archive is asked about. */
export const POLL_MS = 1500;
export const PREPARING_TEXT = "Preparing your archive…";
export const FAILED_TEXT = "The export didn't finish. Try again.";
export const EXPIRED_TEXT =
  "This export has expired. Export everything again for a new one.";

const whenFormat = new Intl.DateTimeFormat("en", {
  dateStyle: "medium",
  timeStyle: "short",
});

/**
 * "Export everything" on the Memory page. The API says where an archive is (queued, ready,
 * failed or expired) and when its link ends; this panel only shows that.
 */
export function ExportPanel() {
  const demo = useIsDemo();
  const [current, setCurrent] = useState<ExportStatus | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  // While an archive is being prepared, ask again until the API says it is ready or failed.
  useEffect(() => {
    if (current?.status !== "queued") return;
    let live = true;
    const timer = setTimeout(() => {
      void api()
        .exportStatus(current.id)
        .then((result) => {
          if (!live) return;
          if (result.ok) setCurrent(result.data);
          else setError(failureText(result));
        });
    }, POLL_MS);
    return () => {
      live = false;
      clearTimeout(timer);
    };
  }, [current]);

  async function start() {
    setBusy(true);
    setError(null);
    const result = await api().startExport();
    setBusy(false);
    if (result.ok) setCurrent(result.data);
    else setError(failureText(result));
  }

  // A failed status check leaves the row queued; the button comes back so the learner can ask
  // again (a second request returns the same queued row).
  const preparing = (current?.status === "queued" && !error) || busy;
  return (
    <section aria-labelledby="export-title" className="space-y-2">
      <h2 id="export-title" className="font-display text-lg">
        Export everything
      </h2>
      <p className="text-sm text-muted-foreground">
        A JSON file with what Synapse knows about how you learn. The link works
        for 24 hours.
      </p>
      <Button
        variant="outline"
        disabled={preparing || demo}
        title={demo ? DEMO_WRITE_TOOLTIP : undefined}
        onClick={() => void start()}
        aria-describedby={current ? "export-state" : undefined}
      >
        {current?.status === "failed" ? "Try again" : "Export everything"}
      </Button>
      <DemoHint />
      <div
        id="export-state"
        role="status"
        aria-live="polite"
        className="text-sm"
      >
        {current?.status === "queued" || (busy && !current) ? (
          <p aria-busy="true">{PREPARING_TEXT}</p>
        ) : null}
        {current?.status === "ready" ? (
          <p>
            <a
              href={exportDownloadUrl(current.id)}
              className="font-medium text-primary underline underline-offset-4"
            >
              Download your archive
            </a>
            {current.expires_at ? (
              <span className="text-muted-foreground">
                {" "}
                Link expires {whenFormat.format(new Date(current.expires_at))}.
              </span>
            ) : null}
          </p>
        ) : null}
        {current?.status === "expired" ? (
          <p className="text-muted-foreground">{EXPIRED_TEXT}</p>
        ) : null}
      </div>
      {current?.status === "failed" || error ? (
        <p role="alert" className="text-destructive">
          {error ?? FAILED_TEXT}
        </p>
      ) : null}
    </section>
  );
}
