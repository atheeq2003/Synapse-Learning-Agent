"use client";

import { useRouter } from "next/navigation";
import { type FormEvent, useRef, useState } from "react";

import { SignedInPage } from "@/components/signed-in-page";
import { DemoHint, useIsDemo } from "@/components/demo-context";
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
import { api } from "@/lib/api";
import { ACCOUNT_DELETING_REASON, failureText } from "@/lib/messages";

/** The word the learner types to confirm. The API checks it again. */
export const CONFIRM_WORD = "delete";

/** `/settings/delete-account`: what deleting loses, and a confirm dialog that asks for the word. */
export function DeleteAccountScreen() {
  const router = useRouter();
  return (
    <SignedInPage>
      <DeleteAccount
        onDeleted={() => router.replace(`/?reason=${ACCOUNT_DELETING_REASON}`)}
      />
    </SignedInPage>
  );
}

export function DeleteAccount({ onDeleted }: { onDeleted: () => void }) {
  const demo = useIsDemo();
  const [open, setOpen] = useState(false);
  const opener = useRef<HTMLButtonElement>(null);
  return (
    <section aria-labelledby="delete-title" className="max-w-2xl space-y-4">
      <h1 id="delete-title" className="font-display text-display">
        Delete account
      </h1>
      <p className="text-muted-foreground">
        Deleting your account removes everything in it: your maps, answers,
        tutor threads and learning memory. It signs you out everywhere and
        finishes within 24 hours. This can&apos;t be undone.
      </p>
      <Button
        ref={opener}
        variant="destructive"
        disabled={demo}
        title={demo ? DEMO_WRITE_TOOLTIP : undefined}
        onClick={() => setOpen(true)}
      >
        Delete account
      </Button>
      <DemoHint />
      <Dialog open={open} onOpenChange={setOpen}>
        {/* Radix returns focus only to a Dialog.Trigger; this dialog has none, so do it here. */}
        <DialogContent
          onCloseAutoFocus={(event) => {
            event.preventDefault();
            opener.current?.focus();
          }}
        >
          {/* Mounted only while open, so every opening starts with an empty field. */}
          <ConfirmDelete
            onCancel={() => setOpen(false)}
            onDeleted={onDeleted}
          />
        </DialogContent>
      </Dialog>
    </section>
  );
}

function ConfirmDelete({
  onCancel,
  onDeleted,
}: {
  onCancel: () => void;
  onDeleted: () => void;
}) {
  const [typed, setTyped] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const ready = typed.trim().toLowerCase() === CONFIRM_WORD;

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (!ready || busy) return;
    setBusy(true);
    setError(null);
    const result = await api().requestDeletion(typed);
    if (result.ok) {
      onDeleted();
      return;
    }
    setBusy(false);
    setError(failureText(result));
  }

  return (
    <form onSubmit={(event) => void submit(event)} className="space-y-4">
      <DialogTitle className="font-display text-xl">
        Delete your account?
      </DialogTitle>
      <DialogDescription>
        Everything in your account will be deleted and you will be signed out
        everywhere. This finishes within 24 hours and can&apos;t be undone.
      </DialogDescription>
      <div className="space-y-2">
        <Label htmlFor="confirm-delete">
          Type <strong>{CONFIRM_WORD}</strong> to confirm
        </Label>
        <Input
          id="confirm-delete"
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
          Delete my account
        </Button>
      </div>
    </form>
  );
}
