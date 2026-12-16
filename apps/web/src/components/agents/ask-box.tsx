"use client";

import { useIsDemo } from "@/components/demo-context";
import { type FormEvent, useEffect, useRef, useState } from "react";

import { ActivityPanel } from "@/components/agents/activity-panel";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { type StartFailure, runsLeftText, resetText, startFailure } from "@/lib/agents/copy";
import { type AgentAllowance, api } from "@/lib/api";
import { DEMO_WRITE_TOOLTIP } from "@/lib/demo";
import type { SourceFactory } from "@/lib/map/source";

export const EXAMPLES = [
  "Plan my week",
  "Learn Transformers in two weeks",
  "Explain backpropagation",
] as const;

/** Today's date in UTC, as the API counts days. */
export function todayOn(now: Date = new Date()): string {
  return now.toISOString().slice(0, 10);
}

/** Plan dates default to two weeks from today, in UTC. */
export function defaultDueOn(now: Date = new Date()): string {
  return todayOn(new Date(now.getTime() + 14 * 24 * 60 * 60 * 1000));
}

/** The ask box's starting text and plan dates, from the page address (the plan view's "Ask again"). */
export function initialFromQuery(search: string): {
  request: string;
  dueOn: string | null;
  minutes: string | null;
} {
  const query = new URLSearchParams(search);
  return {
    request: query.get("ask") ?? "",
    dueOn: query.get("due"),
    minutes: query.get("minutes"),
  };
}

type Props = {
  /** The stream source for the run's activity panel; tests pass a stand-in. */
  createSource?: SourceFactory;
};

/**
 * The ask box on the dashboard: one text field, examples, the runs left today, and the run's
 * activity panel once it starts. It is hidden for demo accounts and on instances with agents off
 * (the allowance says so). It sends what the learner typed; the API decides what runs.
 */
export function AskBox({ createSource }: Props) {
  // The page address is read once, before the first render: the form is drawn only after the
  // allowance answers, so the server and the first client render agree.
  const [prefill] = useState(() =>
    typeof window === "undefined"
      ? initialFromQuery("")
      : initialFromQuery(window.location.search),
  );
  const [allowance, setAllowance] = useState<AgentAllowance | null>(null);
  const demo = useIsDemo();
  const [text, setText] = useState(prefill.request);
  const [dueOn, setDueOn] = useState(prefill.dueOn ?? defaultDueOn());
  const [minutes, setMinutes] = useState(prefill.minutes ?? "60");
  const [runId, setRunId] = useState<string | null>(null);
  const [failure, setFailure] = useState<StartFailure | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const [limitReached, setLimitReached] = useState(false);
  const pendingKey = useRef<{ signature: string; key: string } | null>(null);

  useEffect(() => {
    let live = true;
    void api()
      .agentAllowance()
      .then((result) => {
        if (live && result.ok) {
          setAllowance(result.data);
          if (result.data.runs_left <= 0) setLimitReached(true);
        }
      });
    return () => {
      live = false;
    };
  }, []);

  // Hidden until the allowance says agents are available here: instances with agents off and a
  // failed read show nothing. A visitor of the demo sees the box, disabled.
  if (allowance === null || (!allowance.available && !demo)) return null;

  const blocked = demo || limitReached || allowance.runs_left <= 0;
  const minutesValue = Number(minutes);
  const minutesOk = Number.isInteger(minutesValue) && minutesValue >= 15 && minutesValue <= 480;

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const request = text.trim();
    if (request === "" || submitting || blocked || !minutesOk) return;
    setSubmitting(true);
    setFailure(null);
    // The same key while the learner retries the same ask, so a retry cannot start a second run.
    const signature = `${request}|${dueOn}|${minutesValue}`;
    if (pendingKey.current?.signature !== signature) {
      pendingKey.current = { signature, key: crypto.randomUUID() };
    }
    const result = await api().startAgentRun(request, pendingKey.current.key, {
      due_on: dueOn,
      daily_minutes: minutesValue,
    });
    setSubmitting(false);
    if (result.ok) {
      pendingKey.current = null;
      // The count the box shows is this learner's; one more run is now used today.
      setAllowance((current) =>
        current === null ? current : { ...current, runs_left: Math.max(0, current.runs_left - 1) },
      );
      setRunId(result.data.run_id);
      return;
    }
    const copy = startFailure(result.code, allowance?.resets_at ?? null);
    setFailure(copy);
    if (copy.dailyLimit) setLimitReached(true);
  }

  function askAgain() {
    setRunId(null);
    setText("");
    setFailure(null);
  }

  return (
    <section id="ask" aria-labelledby="ask-title" data-testid="ask-box" className="space-y-3">
      <h2 id="ask-title" className="text-lg font-medium">
        Ask Synapse
      </h2>

      {runId === null ? (
        <form onSubmit={(event) => void submit(event)} className="space-y-3">
          <div className="space-y-1">
            <label htmlFor="ask-request" className="text-sm font-medium">
              What do you want to do?
            </label>
            <Input
              id="ask-request"
              value={text}
              onChange={(event) => setText(event.target.value)}
              disabled={blocked || submitting}
              maxLength={500}
              placeholder="Learn a topic, explain a concept or plan for a goal"
              aria-describedby="ask-runs-left"
            />
          </div>

          <div role="group" aria-label="Examples" className="flex flex-wrap gap-2">
            {EXAMPLES.map((example) => (
              <Button
                key={example}
                type="button"
                variant="outline"
                size="sm"
                disabled={blocked || submitting}
                onClick={() => setText(example)}
              >
                {example}
              </Button>
            ))}
          </div>

          <details className="text-sm">
            <summary className="cursor-pointer">Plan dates</summary>
            <div className="mt-2 flex flex-wrap items-end gap-3">
              <div className="space-y-1">
                <label htmlFor="ask-due" className="block">
                  Finish by
                </label>
                <Input
                  id="ask-due"
                  type="date"
                  value={dueOn}
                  min={todayOn()}
                  onChange={(event) => setDueOn(event.target.value)}
                  disabled={blocked || submitting}
                />
              </div>
              <div className="space-y-1">
                <label htmlFor="ask-minutes" className="block">
                  Minutes a day
                </label>
                <Input
                  id="ask-minutes"
                  type="number"
                  inputMode="numeric"
                  min={15}
                  max={480}
                  value={minutes}
                  onChange={(event) => setMinutes(event.target.value)}
                  disabled={blocked || submitting}
                />
              </div>
            </div>
          </details>

          <div className="flex flex-wrap items-center gap-3">
            <Button
              type="submit"
              disabled={blocked || submitting || text.trim() === "" || !minutesOk}
              title={demo ? DEMO_WRITE_TOOLTIP : undefined}
            >
              {submitting ? "Starting…" : "Ask"}
            </Button>
            <p id="ask-runs-left" className="text-sm text-muted-foreground">
              {demo
                ? DEMO_WRITE_TOOLTIP
                : blocked
                  ? `You've used ${allowance.max_runs} runs today. ${resetText(allowance.resets_at)}.`
                  : runsLeftText(allowance.runs_left, allowance.max_runs)}
            </p>
          </div>

          {failure ? (
            <div role="alert" className="space-y-1 text-sm text-destructive">
              <p>{failure.message}</p>
              {failure.actions.length > 0 ? (
                <p className="text-muted-foreground">{failure.actions.join(" · ")}</p>
              ) : null}
            </div>
          ) : null}
        </form>
      ) : (
        <ActivityPanel runId={runId} createSource={createSource} onAskAgain={askAgain} />
      )}
    </section>
  );
}
