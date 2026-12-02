"use client";

import { type FormEvent, useState } from "react";

import { Notice } from "@/components/auth-card";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { useCooldown } from "@/hooks/use-cooldown";
import type { Result } from "@/lib/api";
import { failureText } from "@/lib/messages";

type Props = {
  mode: "sign-in" | "sign-up";
  submitLabel: string;
  onSubmit: (email: string, password: string) => Promise<Result<unknown>>;
  onDone: (email: string) => void;
};

export function CredentialsForm({ mode, submitLabel, onSubmit, onDone }: Props) {
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const cooldown = useCooldown();

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    const email = String(form.get("email") ?? "").trim();
    setBusy(true);
    setError(null);
    const result = await onSubmit(email, String(form.get("password") ?? ""));
    setBusy(false);
    if (result.ok) return onDone(email);
    setError(failureText(result));
    if (result.code === "rate_limited") cooldown.start(result.retryAfter);
  }

  return (
    <form onSubmit={submit} className="space-y-4" noValidate>
      {error ? <Notice kind="error">{error}</Notice> : null}
      <div className="space-y-2">
        <Label htmlFor="email">Email</Label>
        <Input id="email" name="email" type="email" autoComplete="email" required />
      </div>
      <div className="space-y-2">
        <Label htmlFor="password">Password</Label>
        <Input
          id="password"
          name="password"
          type="password"
          autoComplete={mode === "sign-up" ? "new-password" : "current-password"}
          maxLength={128}
          required
        />
        {mode === "sign-up" ? (
          <p className="text-xs text-muted-foreground">12 to 128 characters.</p>
        ) : null}
      </div>
      <Button type="submit" className="w-full" disabled={busy || cooldown.waiting}>
        {cooldown.waiting ? `${submitLabel} (${cooldown.remaining})` : submitLabel}
      </Button>
    </form>
  );
}
