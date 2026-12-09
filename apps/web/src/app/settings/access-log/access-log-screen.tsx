"use client";

import { useCallback, useEffect, useState } from "react";

import { SignedInPage } from "@/components/signed-in-page";
import { Button } from "@/components/ui/button";
import { type AccessLogEvent, type AccessLogPage, api, type Result } from "@/lib/api";
import { eventText, resultText, timeText } from "@/lib/access-log";
import { failureText } from "@/lib/messages";

/** `/settings/access-log`: the security events on your own account, newest first. */
export function AccessLogScreen() {
  return (
    <SignedInPage>
      <AccessLogList />
    </SignedInPage>
  );
}

export function AccessLogList() {
  const [items, setItems] = useState<AccessLogEvent[] | null>(null);
  const [next, setNext] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [attempt, setAttempt] = useState(0);

  const show = useCallback((cursor: string | null, result: Result<AccessLogPage>) => {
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

  useEffect(() => {
    let live = true;
    void api()
      .accessLog(null)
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
    show(cursor, await api().accessLog(cursor));
    setBusy(false);
  }

  return (
    <section aria-labelledby="access-log-title" className="max-w-2xl space-y-4">
      <h1 id="access-log-title" className="font-display text-display">
        Access log
      </h1>
      <p className="text-muted-foreground">
        Security events on your account, newest first.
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
        <p aria-busy="true">Loading the access log…</p>
      ) : items.length === 0 ? (
        <p className="text-muted-foreground">No security events yet.</p>
      ) : (
        <table className="w-full border-collapse text-left text-sm">
          <thead>
            <tr className="border-b border-border text-muted-foreground">
              <th scope="col" className="py-2 pr-4 font-medium">
                Time
              </th>
              <th scope="col" className="py-2 pr-4 font-medium">
                Event
              </th>
              <th scope="col" className="py-2 font-medium">
                Result
              </th>
            </tr>
          </thead>
          <tbody>
            {items.map((item) => (
              <tr key={item.id} className="border-b border-border">
                <td className="py-2 pr-4">{timeText(item.occurred_at)}</td>
                <td className="py-2 pr-4">{eventText(item.event)}</td>
                <td className="py-2">{resultText(item.result)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {next ? (
        <Button variant="outline" disabled={busy} onClick={() => void loadMore(next)}>
          Load more
        </Button>
      ) : null}
    </section>
  );
}
