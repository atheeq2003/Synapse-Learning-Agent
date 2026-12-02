"use client";

import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { type FormEvent, useEffect, useRef, useState, useSyncExternalStore } from "react";

import { AuthCard, Notice } from "@/components/auth-card";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { useCooldown } from "@/hooks/use-cooldown";
import { api } from "@/lib/api";
import { failureText } from "@/lib/messages";
import { PENDING_EMAIL_KEY } from "@/lib/pending-email";

type Status = "idle" | "checking" | "confirmed" | "failed";

export function ConfirmScreen() {
  const token = useSearchParams().get("token");
  const [status, setStatus] = useState<Status>(token ? "checking" : "idle");
  const [error, setError] = useState<string | null>(null);

  const started = useRef<string | null>(null);

  useEffect(() => {
    // Once per token: StrictMode runs effects twice, and a second post would say already used.
    if (!token || started.current === token) return;
    started.current = token;
    // The token is single use; take it out of the address bar and history.
    window.history.replaceState(null, "", window.location.pathname);
    void api()
      .confirmEmail(token)
      .then((result) => {
        if (result.ok) {
          setStatus("confirmed");
        } else {
          setStatus("failed");
          setError(failureText(result));
        }
      });
  }, [token]);

  return (
    <AuthCard title="Confirm your email">
      {status === "checking" ? <Notice>Confirming your address.</Notice> : null}
      {status === "confirmed" ? (
        <>
          <Notice>Email confirmed.</Notice>
          <Button asChild className="w-full">
            <Link href="/sign-in?confirmed=1">Sign in</Link>
          </Button>
        </>
      ) : null}
      {status === "failed" && error ? <Notice kind="error">{error}</Notice> : null}
      {status === "idle" || status === "failed" ? <ResendForm intro={status === "idle"} /> : null}
    </AuthCard>
  );
}

const subscribeNever = () => () => {};

/** The address the sign-up step left behind; empty when storage is unavailable. */
function pendingEmail(): string {
  try {
    return sessionStorage.getItem(PENDING_EMAIL_KEY) ?? "";
  } catch {
    return "";
  }
}

function ResendForm({ intro }: { intro: boolean }) {
  const remembered = useSyncExternalStore(subscribeNever, pendingEmail, () => "");
  const [typed, setTyped] = useState<string | null>(null);
  const email = typed ?? remembered;
  const [message, setMessage] = useState<{ kind: "note" | "error"; text: string } | null>(null);
  const cooldown = useCooldown();

  async function resend(event: FormEvent) {
    event.preventDefault();
    setMessage(null);
    const result = await api().resendConfirmation(email.trim());
    if (result.ok) {
      setMessage({ kind: "note", text: "If that address has an account, a new link is on its way." });
    } else {
      setMessage({ kind: "error", text: failureText(result) });
      if (result.code === "rate_limited") cooldown.start(result.retryAfter);
    }
  }

  return (
    <form onSubmit={resend} className="space-y-4" noValidate>
      {intro ? <p className="text-sm">We sent a link to your email. Open it to confirm your address.</p> : null}
      {message ? <Notice kind={message.kind}>{message.text}</Notice> : null}
      <div className="space-y-2">
        <Label htmlFor="email">Email</Label>
        <Input
          id="email"
          type="email"
          autoComplete="email"
          required
          value={email}
          onChange={(event) => setTyped(event.target.value)}
        />
      </div>
      <Button type="submit" variant="outline" className="w-full" disabled={cooldown.waiting || !email}>
        {cooldown.waiting ? `Resend link (${cooldown.remaining})` : "Resend link"}
      </Button>
    </form>
  );
}
