"use client";

import { useRouter } from "next/navigation";
import { type ReactNode, useEffect, useState } from "react";

import { AppShell } from "@/components/app-shell";
import { api, SIGN_IN_PATH, SIGNED_OUT_REASON } from "@/lib/api";

type State =
  | { kind: "loading" }
  | { kind: "error" }
  | { kind: "ready"; email: string; emailConfirmed: boolean };

/** A page inside the app shell. Without a working session it goes to sign-in. */
export function SignedInPage({ children }: { children: ReactNode }) {
  const router = useRouter();
  const [state, setState] = useState<State>({ kind: "loading" });

  useEffect(() => {
    let live = true;
    void api()
      .me()
      .then((result) => {
        if (!live) return;
        if (result.ok)
          setState({
            kind: "ready",
            email: result.data.email,
            emailConfirmed: result.data.email_confirmed,
          });
        else if (result.status === 401) router.replace(SIGN_IN_PATH);
        else setState({ kind: "error" });
      });
    return () => {
      live = false;
    };
  }, [router]);

  if (state.kind === "loading")
    return <div aria-busy="true" className="min-h-dvh bg-canvas" />;
  if (state.kind === "error") {
    return (
      <main className="flex min-h-dvh items-center justify-center bg-canvas p-6">
        <p role="alert">
          Can&apos;t reach Synapse. Check your connection and try again.
        </p>
      </main>
    );
  }
  return (
    <AppShell
      email={state.email}
      emailConfirmed={state.emailConfirmed}
      onSignedOut={() =>
        router.replace(`${SIGN_IN_PATH}?reason=${SIGNED_OUT_REASON}`)
      }
    >
      {children}
    </AppShell>
  );
}
