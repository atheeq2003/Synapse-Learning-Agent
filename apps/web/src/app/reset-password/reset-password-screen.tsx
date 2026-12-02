"use client";

import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { type FormEvent, useEffect, useState } from "react";

import { AuthCard, Notice } from "@/components/auth-card";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { useCooldown } from "@/hooks/use-cooldown";
import { api } from "@/lib/api";
import { failureText } from "@/lib/messages";

/** The emailed link opens this page with a token: set a new password. Without one: ask for a link. */
export function ResetPasswordScreen() {
  const router = useRouter();
  // The token is single use: keep it in state and take it out of the address bar and history.
  const [token, setToken] = useState(useSearchParams().get("token"));
  const [expired, setExpired] = useState<string | null>(null);

  useEffect(() => {
    if (token) window.history.replaceState(null, "", window.location.pathname);
  }, [token]);

  return (
    <AuthCard title={token ? "Choose a new password" : "Reset your password"}>
      {token ? (
        <NewPasswordForm
          token={token}
          onDone={() => router.replace("/sign-in?reset=1")}
          onRefused={(message) => {
            // A link that is wrong, old or used cannot work again: ask for a new one.
            setExpired(message);
            setToken(null);
          }}
        />
      ) : (
        <RequestForm refusal={expired} />
      )}
      <p className="text-sm text-muted-foreground">
        <Link href="/sign-in" className="text-primary underline-offset-4 hover:underline">
          Back to sign in
        </Link>
      </p>
    </AuthCard>
  );
}

const LINK_PROBLEMS = new Set(["token_invalid", "token_expired", "token_used"]);

function NewPasswordForm({
  token,
  onDone,
  onRefused,
}: {
  token: string;
  onDone: () => void;
  onRefused: (message: string) => void;
}) {
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const cooldown = useCooldown();

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const password = String(new FormData(event.currentTarget).get("password") ?? "");
    setBusy(true);
    setError(null);
    const result = await api().resetPassword(token, password);
    setBusy(false);
    if (result.ok) return onDone();
    if (LINK_PROBLEMS.has(result.code)) return onRefused(failureText(result));
    setError(
      result.code === "validation_failed"
        ? "A password has 12 to 128 characters."
        : failureText(result),
    );
    if (result.code === "rate_limited") cooldown.start(result.retryAfter);
  }

  return (
    <form onSubmit={submit} className="space-y-4" noValidate>
      {error ? <Notice kind="error">{error}</Notice> : null}
      <div className="space-y-2">
        <Label htmlFor="password">New password</Label>
        <Input
          id="password"
          name="password"
          type="password"
          autoComplete="new-password"
          maxLength={128}
          required
        />
        <p className="text-xs text-muted-foreground">12 to 128 characters.</p>
      </div>
      <Button type="submit" className="w-full" disabled={busy || cooldown.waiting}>
        {cooldown.waiting ? `Set password (${cooldown.remaining})` : "Set password"}
      </Button>
    </form>
  );
}

function RequestForm({ refusal }: { refusal: string | null }) {
  const [message, setMessage] = useState<{ kind: "note" | "error"; text: string } | null>(null);
  const [busy, setBusy] = useState(false);
  const cooldown = useCooldown();

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const email = String(new FormData(event.currentTarget).get("email") ?? "").trim();
    setBusy(true);
    setMessage(null);
    const result = await api().requestPasswordReset(email);
    setBusy(false);
    if (result.ok) {
      // The same answer whether or not the address has an account.
      setMessage({ kind: "note", text: "If that address has an account, a reset link is on its way." });
    } else {
      setMessage({ kind: "error", text: failureText(result) });
      if (result.code === "rate_limited") cooldown.start(result.retryAfter);
    }
  }

  return (
    <form onSubmit={submit} className="space-y-4" noValidate>
      {refusal && !message ? <Notice kind="error">{refusal}</Notice> : null}
      {message ? <Notice kind={message.kind}>{message.text}</Notice> : null}
      <p className="text-sm">Enter your email and we will send you a link to set a new password.</p>
      <div className="space-y-2">
        <Label htmlFor="email">Email</Label>
        <Input id="email" name="email" type="email" autoComplete="email" required />
      </div>
      <Button type="submit" className="w-full" disabled={busy || cooldown.waiting}>
        {cooldown.waiting ? `Send link (${cooldown.remaining})` : "Send link"}
      </Button>
    </form>
  );
}
