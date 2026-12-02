"use client";

import { useCallback, useEffect, useState } from "react";

import { SignedInPage } from "@/components/signed-in-page";
import { Button } from "@/components/ui/button";
import { api, type Result, type SessionItem, type SessionList } from "@/lib/api";
import { failureText } from "@/lib/messages";
import { lastActiveText, placeText } from "@/lib/sessions";

/** `/settings/sessions`: where you are signed in, with a way to sign other devices out. */
export function SessionsScreen() {
  return (
    <SignedInPage>
      <SessionsList />
    </SignedInPage>
  );
}

export function SessionsList() {
  const [items, setItems] = useState<SessionItem[] | null>(null);
  const [next, setNext] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const show = useCallback((cursor: string | null, result: Result<SessionList>) => {
    if (!result.ok) {
      setError(failureText(result));
      return;
    }
    setError(null);
    setItems((current) =>
      cursor && current ? [...current, ...result.data.items] : result.data.items,
    );
    setNext(result.data.next_cursor);
  }, []);

  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    let live = true;
    void api()
      .sessions(null)
      .then((result) => {
        if (live) show(null, result);
      });
    return () => {
      live = false;
    };
  }, [show, attempt]);

  function retry() {
    setError(null);
    setAttempt((n) => n + 1);
  }

  async function loadMore(cursor: string) {
    setBusy(true);
    show(cursor, await api().sessions(cursor));
    setBusy(false);
  }

  async function revoke(id: string) {
    const result = await api().revokeSession(id);
    // A session that is already gone is the outcome the user wanted.
    if (result.ok || result.status === 404) {
      setError(null);
      setItems((current) => current?.filter((item) => item.id !== id) ?? null);
    } else {
      setError(failureText(result));
    }
  }

  return (
    <section aria-labelledby="sessions-title" className="max-w-2xl space-y-4">
      <h1 id="sessions-title" className="font-display text-display">
        Sessions
      </h1>
      <p className="text-muted-foreground">
        Where you are signed in. Sign out a device you don&apos;t use or no longer have.
      </p>
      {error ? (
        <p role="alert" className="text-destructive">
          {error}
        </p>
      ) : null}
      {items === null && error ? (
        <Button variant="outline" onClick={retry}>
          Try again
        </Button>
      ) : items === null ? (
        <p aria-busy="true">Loading sessions…</p>
      ) : (
        <ul className="divide-y divide-border rounded-md border border-border">
          {items.map((item) => (
            <li key={item.id} className="flex items-center justify-between gap-4 p-4">
              <div>
                <p className="font-medium">
                  {item.device}
                  {item.current ? (
                    <span className="ml-2 rounded-full bg-muted px-2 py-0.5 text-xs">
                      This device
                    </span>
                  ) : null}
                </p>
                <p className="text-sm text-muted-foreground">
                  {placeText(item.country)} · {lastActiveText(item.last_seen_at)}
                </p>
              </div>
              {item.current ? null : (
                <Button
                  variant="outline"
                  size="sm"
                  onClick={() => void revoke(item.id)}
                  aria-label={`Sign out ${item.device}, ${lastActiveText(item.last_seen_at)}`}
                >
                  Sign out
                </Button>
              )}
            </li>
          ))}
        </ul>
      )}
      {next ? (
        <Button variant="outline" disabled={busy} onClick={() => void loadMore(next)}>
          Load more
        </Button>
      ) : null}
    </section>
  );
}
