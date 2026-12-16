"use client";

import { useIsDemo } from "@/components/demo-context";
import { DEMO_WRITE_TOOLTIP } from "@/lib/demo";
import Link from "next/link";
import { useCallback, useEffect, useState } from "react";

import { useNewTopic } from "@/components/new-topic-provider";
import { SignedInPage } from "@/components/signed-in-page";
import { ProgressBar } from "@/components/topics/progress-bar";
import { Button } from "@/components/ui/button";
import { api, type TopicListItem } from "@/lib/api";
import { failureText } from "@/lib/messages";

/** `/topics`: every topic you started, with how much of it you know. It only renders what the API sends. */
export function TopicsScreen() {
  return (
    <SignedInPage>
      <TopicsList />
    </SignedInPage>
  );
}

export function TopicsList() {
  const isDemo = useIsDemo();
  const [items, setItems] = useState<TopicListItem[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [attempt, setAttempt] = useState(0);
  const { openNewTopic } = useNewTopic();

  useEffect(() => {
    let live = true;
    void api()
      .topics()
      .then((result) => {
        if (!live) return;
        if (result.ok) {
          setError(null);
          setItems(result.data.items);
        } else {
          setError(failureText(result));
        }
      });
    return () => {
      live = false;
    };
  }, [attempt]);

  const retry = useCallback(() => {
    setError(null);
    setAttempt((n) => n + 1);
  }, []);

  return (
    <section aria-labelledby="topics-title" className="max-w-2xl space-y-4">
      <h1 id="topics-title" className="font-display text-display">
        Topics
      </h1>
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
        <p aria-busy="true">Loading topics…</p>
      ) : items.length === 0 ? (
        <div className="space-y-3">
          <p className="text-muted-foreground">
            No topics yet. Start with one you want to learn.
          </p>
          <Button onClick={openNewTopic} disabled={isDemo} title={isDemo ? DEMO_WRITE_TOOLTIP : undefined}>
            New topic
          </Button>
        </div>
      ) : (
        <ul className="space-y-3">
          {items.map((item) => (
            <li key={item.topic_id}>
              <Link
                href={`/topics/${item.topic_id}`}
                className="block space-y-3 rounded-md border border-border p-4 hover:bg-muted focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring"
              >
                <span className="block font-medium">{item.name}</span>
                {item.map_ready ? (
                  <ProgressBar counts={item.counts} />
                ) : (
                  <span className="block text-sm text-muted-foreground">
                    The map is still being built.
                  </span>
                )}
              </Link>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}
