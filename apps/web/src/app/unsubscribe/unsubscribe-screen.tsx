"use client";

import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { useEffect, useRef, useState } from "react";

import { AuthCard, Notice } from "@/components/auth-card";
import { Button } from "@/components/ui/button";
import { api } from "@/lib/api";
import { failureText } from "@/lib/messages";

type Status = "idle" | "working" | "off" | "failed";

/** `/unsubscribe?token=…`: the link in a reminder email. It turns reminders off with the signed
 *  token alone, so no sign-in is asked for. */
export function UnsubscribeScreen() {
  const token = useSearchParams().get("token");
  const [status, setStatus] = useState<Status>(token ? "working" : "idle");
  const [error, setError] = useState<string | null>(null);
  const started = useRef<string | null>(null);

  useEffect(() => {
    // Once per token: StrictMode runs effects twice, and the link is good for one call anyway.
    if (!token || started.current === token) return;
    started.current = token;
    // Take the token out of the address bar and history.
    window.history.replaceState(null, "", window.location.pathname);
    void api()
      .unsubscribeReminders(token)
      .then((result) => {
        if (result.ok) {
          setStatus("off");
        } else {
          setStatus("failed");
          setError(failureText(result));
        }
      });
  }, [token]);

  return (
    <AuthCard title="Review reminders">
      {status === "working" ? <Notice>Turning reminders off.</Notice> : null}
      {status === "off" ? (
        <>
          <Notice>Reminders are off. You will not get review emails.</Notice>
          <p className="text-sm">You can turn them back on in Settings, after you sign in.</p>
          <Button asChild variant="outline" className="w-full">
            <Link href="/sign-in">Sign in</Link>
          </Button>
        </>
      ) : null}
      {status === "failed" && error ? <Notice kind="error">{error}</Notice> : null}
      {status === "idle" ? (
        <Notice kind="error">This link is not valid. Turn reminders off in Settings instead.</Notice>
      ) : null}
    </AuthCard>
  );
}
