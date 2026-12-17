"use client";

import { type FormEvent, useEffect, useState } from "react";

import { SignedInPage } from "@/components/signed-in-page";
import { DemoHint, useIsDemo } from "@/components/demo-context";
import { Button } from "@/components/ui/button";
import { DEMO_WRITE_TOOLTIP } from "@/lib/demo";
import { Label } from "@/components/ui/label";
import { useInstance } from "@/hooks/use-instance";
import { api, type Reminders } from "@/lib/api";
import { failureText } from "@/lib/messages";

export const UNAVAILABLE_TEXT = "Review reminders are not available on this instance.";
const HOURS = Array.from({ length: 24 }, (_, hour) => hour);

/** The learner's browser time zone, the one the reminder hour is read in. */
export function browserZone(): string {
  return Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC";
}

function hourText(hour: number): string {
  return `${String(hour).padStart(2, "0")}:00`;
}

/** `/settings/reminders`: turn the one daily review email on or off, and pick its hour. The
 *  browser's time zone is sent with each save, so the hour is read in the zone the learner is in. */
export function RemindersScreen() {
  const instance = useInstance();
  const enabled = instance?.flags.reminders === true;
  const demo = useIsDemo();
  const [saved, setSaved] = useState<Reminders | null>(null);
  const [draftOn, setDraftOn] = useState(true);
  const [draftHour, setDraftHour] = useState(8);
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!enabled) return;
    let live = true;
    void api()
      .reminders()
      .then((result) => {
        if (!live) return;
        if (result.ok) {
          setSaved(result.data);
          setDraftOn(result.data.enabled);
          setDraftHour(result.data.hour);
        } else {
          setError(failureText(result));
        }
      });
    return () => {
      live = false;
    };
  }, [enabled]);

  async function save(event: FormEvent) {
    event.preventDefault();
    if (busy) return;
    setBusy(true);
    setError(null);
    setNote(null);
    const result = await api().saveReminders({
      enabled: draftOn,
      hour: draftHour,
      timezone: browserZone(),
    });
    setBusy(false);
    if (result.ok) {
      setSaved(result.data);
      setNote("Saved.");
    } else {
      setError(failureText(result));
    }
  }

  return (
    <SignedInPage>
      <h1 className="font-display text-display">Reminders</h1>
      {instance !== null && !enabled ? <p className="mt-6 text-muted-foreground">{UNAVAILABLE_TEXT}</p> : null}
      {enabled ? (
        <form onSubmit={(event) => void save(event)} className="mt-6 space-y-6" aria-labelledby="reminders-title">
          <h2 id="reminders-title" className="sr-only">
            Review reminders
          </h2>
          <p className="text-sm text-muted-foreground">
            One email a day, and only when reviews are due. Times are in{" "}
            {saved?.timezone ?? browserZone()}.
          </p>

          <div className="flex items-center gap-3">
            <input
              disabled={demo}
              id="reminders-on"
              type="checkbox"
              className="size-4"
              checked={draftOn}
              onChange={(event) => setDraftOn(event.target.checked)}
            />
            <Label htmlFor="reminders-on">Send me a reminder when reviews are due</Label>
          </div>

          <div className="space-y-2">
            <Label htmlFor="reminders-hour">Reminder time</Label>
            <select
              id="reminders-hour"
              value={draftHour}
              disabled={!draftOn || demo}
              onChange={(event) => setDraftHour(Number(event.target.value))}
              className="block h-9 rounded-md border border-input bg-background px-3 text-sm"
            >
              {HOURS.map((hour) => (
                <option key={hour} value={hour}>
                  {hourText(hour)}
                </option>
              ))}
            </select>
          </div>

          <div aria-live="polite" className="text-sm">
            {note ? <p>{note}</p> : null}
            {error ? (
              <p role="alert" className="text-destructive">
                {error}
              </p>
            ) : null}
          </div>

          <DemoHint />
          <Button
            type="submit"
            disabled={busy || demo || saved === null}
            title={demo ? DEMO_WRITE_TOOLTIP : undefined}
          >
            Save reminders
          </Button>
        </form>
      ) : null}
    </SignedInPage>
  );
}
