"use client";

import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { useEffect, useState } from "react";

import { AppShell } from "@/components/app-shell";
import { DashboardScreen } from "@/components/dashboard/dashboard-screen";
import { ThemeToggle } from "@/components/theme-toggle";
import { Button } from "@/components/ui/button";
import { Notice } from "@/components/auth-card";
import { useInstance } from "@/hooks/use-instance";
import { api } from "@/lib/api";
import { ACCOUNT_DELETING_MESSAGE, ACCOUNT_DELETING_REASON, failureText } from "@/lib/messages";

type State =
  | { kind: "loading" }
  | { kind: "error" }
  | { kind: "signed-out" }
  | { kind: "signed-in"; email: string; emailConfirmed: boolean; isDemo: boolean };

/** `/`: the landing page when signed out, the app shell when signed in. */
export function HomeScreen() {
  const [state, setState] = useState<State>({ kind: "loading" });
  const [attempt, setAttempt] = useState(0);
  const [demoError, setDemoError] = useState<string | null>(null);
  const instance = useInstance();
  const deleting = useSearchParams().get("reason") === ACCOUNT_DELETING_REASON;

  useEffect(() => {
    let live = true;
    void api()
      .me()
      .then((result) => {
        if (!live) return;
        if (result.ok)
          setState({
            kind: "signed-in",
            email: result.data.email,
            emailConfirmed: result.data.email_confirmed,
            isDemo: result.data.is_demo,
          });
        else setState({ kind: result.status === 401 ? "signed-out" : "error" });
      });
    return () => {
      live = false;
    };
  }, [attempt]);

  function retry() {
    setState({ kind: "loading" });
    setAttempt((count) => count + 1);
  }

  // A visitor gets the demo's session with no form; reading `/me` again shows the dashboard.
  async function tryDemo() {
    setDemoError(null);
    const result = await api().startDemo();
    if (result.ok) retry();
    else setDemoError(failureText(result));
  }

  if (state.kind === "loading")
    return <div aria-busy="true" className="min-h-dvh bg-canvas" />;

  if (state.kind === "error") {
    return (
      <main className="flex min-h-dvh items-center justify-center bg-canvas p-6">
        <div className="space-y-4">
          <p role="alert">
            Can&apos;t reach Synapse. Check your connection and try again.
          </p>
          <Button onClick={retry}>Try again</Button>
        </div>
      </main>
    );
  }

  if (state.kind === "signed-in") {
    return (
      <AppShell
        email={state.email}
        emailConfirmed={state.emailConfirmed}
        isDemo={state.isDemo}
        onSignedOut={() => setState({ kind: "signed-out" })}
      >
        <DashboardScreen />
      </AppShell>
    );
  }

  return (
    <main className="relative flex min-h-dvh items-center justify-center bg-canvas p-6">
      <div className="absolute right-4 top-4">
        <ThemeToggle side="bottom" />
      </div>
      <div className="max-w-xl space-y-6">
        <h1 className="font-display text-display">Synapse</h1>
        {deleting ? <Notice>{ACCOUNT_DELETING_MESSAGE}</Notice> : null}
        <p className="text-chat-body">
          Type a topic. Get a map of what you need to know first, a tutor for
          the gaps and reviews scheduled by code. Open source.
        </p>
        <div className="flex flex-wrap gap-3">
          <Button asChild>
            <Link href="/sign-up">Create an account</Link>
          </Button>
          <Button asChild variant="outline">
            <Link href="/sign-in">Sign in</Link>
          </Button>
          {instance?.flags.demo === true && (
            <Button variant="outline" onClick={() => void tryDemo()}>
              Try the demo
            </Button>
          )}
        </div>
        {demoError === null ? null : <p role="alert">{demoError}</p>}
      </div>
    </main>
  );
}
