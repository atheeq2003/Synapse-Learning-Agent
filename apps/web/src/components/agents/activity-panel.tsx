"use client";

import Link from "next/link";
import { useEffect, useRef, useState } from "react";

import { Button } from "@/components/ui/button";
import { ROUTE_LABELS, nextStepText } from "@/lib/agents/copy";
import { useAgentRun } from "@/lib/agents/stream";
import { api } from "@/lib/api";
import type { SourceFactory } from "@/lib/map/source";

type Props = {
  runId: string;
  /** The stream source; tests pass a stand-in. */
  createSource?: SourceFactory;
  /** Shown once the run has ended, to start another request. */
  onAskAgain?: () => void;
};

/**
 * The activity panel under the ask box: the route as chips, the steps in plain words, a Stop button
 * while the run goes, and once it ends the reason in words and its answer. A partial answer is
 * labelled as partial. It shows what the stream sent; it decides nothing.
 */
export function ActivityPanel({ runId, createSource, onAskAgain }: Props) {
  const { view, cancel } = useAgentRun(runId, createSource);
  const [planId, setPlanId] = useState<string | null>(null);
  const stopped = view.stop !== null;
  const headingRef = useRef<HTMLHeadingElement>(null);
  const stopRef = useRef<HTMLDivElement>(null);

  // The form it replaces has gone, so keyboard focus would fall to the page top: move it here.
  useEffect(() => {
    headingRef.current?.focus();
  }, []);

  // Stop removes its own button, which would drop focus too: land it on the stop message instead.
  useEffect(() => {
    if (!stopped) return;
    const active = document.activeElement;
    if (active === null || active === document.body) stopRef.current?.focus();
  }, [stopped]);

  // A run that stored a plan links to it once it has ended. The stream does not carry the plan id.
  useEffect(() => {
    if (!stopped) return;
    let live = true;
    void api()
      .agentRun(runId)
      .then((result) => {
        if (live && result.ok) setPlanId(result.data.plan_id ?? null);
      });
    return () => {
      live = false;
    };
  }, [stopped, runId]);

  const next = view.stop ? nextStepText(view.stop.reason, view.stop.cancelled) : null;

  return (
    <section
      aria-labelledby="activity-title"
      data-testid="activity-panel"
      className="space-y-4 rounded-lg border border-border p-4"
    >
      <h3 id="activity-title" ref={headingRef} tabIndex={-1} className="text-base font-medium outline-none">
        Activity
      </h3>

      {view.route.length > 0 ? (
        <ul aria-label="Route" className="flex flex-wrap gap-2">
          {view.route.map((name, index) => (
            <li
              key={`${name}-${index}`}
              className="rounded-full border border-border px-3 py-1 text-sm"
            >
              {ROUTE_LABELS[name] ?? "Step"}
            </li>
          ))}
        </ul>
      ) : null}

      <ol aria-label="Steps" aria-live="polite" data-testid="activity-steps" className="space-y-1 text-sm">
        {view.steps.map((line, index) => (
          <li key={index}>{line}</li>
        ))}
      </ol>

      {view.lost ? (
        <p role="alert" className="text-sm text-destructive">
          The connection to this run was lost. Refresh the page to see where it got to.
        </p>
      ) : null}

      {!stopped && !view.lost ? (
        <Button variant="outline" onClick={() => void cancel()}>
          Stop
        </Button>
      ) : null}

      {view.answer ? (
        <div className="space-y-1" data-testid="activity-answer">
          <h4 className="text-sm font-medium">
            {view.answer.partial ? "Partial result" : "Result"}
          </h4>
          {view.answer.partial ? (
            <p className="text-sm text-muted-foreground">
              This is part of an answer. The run stopped before it was finished.
            </p>
          ) : null}
          <p className="whitespace-pre-line">{view.answer.text}</p>
        </div>
      ) : null}

      {view.stop ? (
        <div
          role="status"
          tabIndex={-1}
          ref={stopRef}
          className="space-y-2 outline-none"
          data-testid="activity-stop"
        >
          <p>{view.stop.text}</p>
          {next ? <p className="text-sm text-muted-foreground">{next}</p> : null}
          <div className="flex flex-wrap gap-2">
            {planId ? (
              <Button asChild variant="outline">
                <Link href={`/plans/${planId}`}>Open plan</Link>
              </Button>
            ) : null}
            {onAskAgain ? (
              <Button variant="outline" onClick={onAskAgain}>
                Ask something else
              </Button>
            ) : null}
          </div>
        </div>
      ) : null}
    </section>
  );
}
