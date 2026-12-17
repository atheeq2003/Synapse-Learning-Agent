"use client";

import { type FormEvent, useEffect, useRef, useState } from "react";

import { useIsDemo } from "@/components/demo-context";
import { Button } from "@/components/ui/button";
import { DEMO_WRITE_TOOLTIP } from "@/lib/demo";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { api, type ResetStatus } from "@/lib/api";
import { failureText } from "@/lib/messages";

/** The word the learner types to confirm. The API checks it again. */
export const CONFIRM_WORD = "delete";
/** How often a running reset is asked about. */
export const POLL_MS = 1500;
export const RUNNING_TEXT = "Deleting your memory…";
export const DONE_TEXT =
  "Your memory was deleted. Every concept is back to Unknown.";
export const FAILED_TEXT = "The reset didn't finish. Try again.";

/**
 * "Delete memory" on the Memory page: a confirm dialog that asks for the word, then the reset's
 * progress. The API does the reset and says where it is (queued, done or failed); this panel only
 * shows that. `onDone` runs once the reset is done, so the page can load the now empty list.
 */
export function ResetPanel({ onDone }: { onDone: () => void }) {
  const demo = useIsDemo();
  const [open, setOpen] = useState(false);
  const [current, setCurrent] = useState<ResetStatus | null>(null);
  const [error, setError] = useState<string | null>(null);
  const opener = useRef<HTMLButtonElement>(null);
  const progress = useRef<HTMLDivElement>(null);
  const done = useRef(onDone);
  useEffect(() => {
    done.current = onDone;
  }, [onDone]);

  // While the reset runs, ask again until the API says it is done or failed.
  useEffect(() => {
    if (current?.status !== "queued") return;
    let live = true;
    const timer = setTimeout(() => {
      void api()
        .resetStatus(current.id)
        .then((result) => {
          if (!live) return;
          if (!result.ok) {
            setError(failureText(result));
            return;
          }
          setCurrent(result.data);
          if (result.data.status === "done") done.current();
        });
    }, POLL_MS);
    return () => {
      live = false;
      clearTimeout(timer);
    };
  }, [current]);

  function started(row: ResetStatus) {
    setOpen(false);
    setError(null);
    setCurrent(row);
    if (row.status === "done") done.current();
  }

  // A failed status check leaves the reset running on the server; the button comes back so the
  // learner can ask again (a reset already running is returned, not doubled).
  const running = current?.status === "queued" && !error;
  return (
    <section aria-labelledby="reset-title" className="space-y-2">
      <h2 id="reset-title" className="font-display text-lg">
        Delete memory
      </h2>
      <p className="text-sm text-muted-foreground">
        Start fresh: every concept goes back to Unknown. Your account, sign-in,
        topics and settings stay.
      </p>
      <Button
        ref={opener}
        variant="destructive"
        disabled={running || demo}
        title={demo ? DEMO_WRITE_TOOLTIP : undefined}
        onClick={() => setOpen(true)}
        aria-describedby={current ? "reset-state" : undefined}
      >
        {current?.status === "failed" ? "Try again" : "Delete memory"}
      </Button>
      <div
        ref={progress}
        id="reset-state"
        role="status"
        aria-live="polite"
        tabIndex={-1}
        className="text-sm"
      >
        {running ? <p aria-busy="true">{RUNNING_TEXT}</p> : null}
        {current?.status === "done" ? <p>{DONE_TEXT}</p> : null}
      </div>
      {current?.status === "failed" || error ? (
        <p role="alert" className="text-destructive">
          {error ?? FAILED_TEXT}
        </p>
      ) : null}
      <Dialog open={open} onOpenChange={setOpen}>
        {/* Radix returns focus only to a Dialog.Trigger; this dialog has none, so do it here. A
            started reset disables the opener, so the focus goes to the progress text instead. */}
        <DialogContent
          onCloseAutoFocus={(event) => {
            event.preventDefault();
            if (opener.current?.disabled) progress.current?.focus();
            else opener.current?.focus();
          }}
        >
          {/* Mounted only while open, so every opening starts empty, with a new request key. */}
          <ConfirmReset onCancel={() => setOpen(false)} onStarted={started} />
        </DialogContent>
      </Dialog>
    </section>
  );
}

export function ConfirmReset({
  onCancel,
  onStarted,
}: {
  onCancel: () => void;
  onStarted: (row: ResetStatus) => void;
}) {
  const [typed, setTyped] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  // One key per confirmation: sending it again (a double click, a retry) starts one reset.
  const [key] = useState(() => crypto.randomUUID());
  const ready = typed === CONFIRM_WORD;

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (!ready || busy) return;
    setBusy(true);
    setError(null);
    const result = await api().resetMemory(typed, key);
    setBusy(false);
    if (result.ok) onStarted(result.data);
    else setError(failureText(result));
  }

  return (
    <form onSubmit={(event) => void submit(event)} className="space-y-4">
      <DialogTitle className="font-display text-xl">
        Delete your memory?
      </DialogTitle>
      <DialogDescription>
        This deletes every concept state and the evidence behind it,
        misconception flags, memory notes and tutor threads. Every concept goes
        back to Unknown. Your account and its login stay, with your topics and
        settings. It takes a minute or two and can&apos;t be undone.
      </DialogDescription>
      <div className="space-y-2">
        <Label htmlFor="confirm-reset">
          Type <strong>{CONFIRM_WORD}</strong> to confirm
        </Label>
        <Input
          id="confirm-reset"
          autoComplete="off"
          value={typed}
          onChange={(event) => setTyped(event.target.value)}
        />
      </div>
      {error ? (
        <p role="alert" className="text-sm text-destructive">
          {error}
        </p>
      ) : null}
      <div className="flex justify-end gap-2">
        <Button type="button" variant="outline" onClick={onCancel}>
          Cancel
        </Button>
        <Button type="submit" variant="destructive" disabled={!ready || busy}>
          Delete my memory
        </Button>
      </div>
    </form>
  );
}
