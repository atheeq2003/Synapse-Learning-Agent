"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { useEffect, useState } from "react";

import { DemoHint, useIsDemo } from "@/components/demo-context";
import { Button } from "@/components/ui/button";
import { DEMO_WRITE_TOOLTIP } from "@/lib/demo";
import { type StudyPlan, api } from "@/lib/api";
import { failureText } from "@/lib/messages";
import { kindLabel } from "@/components/dashboard/plan-card";

type Load =
  | { kind: "loading" }
  | { kind: "error"; message: string }
  | { kind: "ready"; plan: StudyPlan };

/** The "Ask again" link: the goal and the dates, in the ask box's own query. */
export function askAgainHref(plan: StudyPlan): string {
  const query = new URLSearchParams({ ask: plan.goal });
  if (plan.due_on) query.set("due", plan.due_on);
  if (plan.daily_minutes) query.set("minutes", String(plan.daily_minutes));
  return `/?${query.toString()}#ask`;
}

const STATUS_TEXT: Readonly<Record<string, string>> = {
  proposed: "Proposed. Accept it to keep it on your dashboard, or discard it.",
  accepted: "Accepted. Its next day is on your dashboard.",
  discarded: "This plan was discarded.",
};

/**
 * One study plan: its days as cards in the order the API sent (prerequisite order), reviews marked,
 * and Accept, Discard or Ask again while it is proposed. The web renders only; it never orders or
 * checks the plan.
 */
export function PlanScreen() {
  const params = useParams<{ plan: string }>();
  const planId = params.plan;
  const [load, setLoad] = useState<Load>({ kind: "loading" });
  const demo = useIsDemo();
  const [pending, setPending] = useState(false);
  const [actionError, setActionError] = useState<string | null>(null);

  useEffect(() => {
    let live = true;
    void api()
      .plan(planId)
      .then((result) => {
        if (!live) return;
        setLoad(
          result.ok
            ? { kind: "ready", plan: result.data }
            : { kind: "error", message: failureText(result) },
        );
      });
    return () => {
      live = false;
    };
  }, [planId]);

  async function act(action: "acceptPlan" | "discardPlan") {
    if (pending) return;
    setPending(true);
    setActionError(null);
    const result = await api()[action](planId);
    setPending(false);
    if (result.ok) setLoad({ kind: "ready", plan: result.data });
    else setActionError(failureText(result));
  }

  if (load.kind === "loading") return <div aria-busy="true" className="min-h-[240px]" />;

  if (load.kind === "error") {
    return (
      <section className="max-w-xl space-y-4">
        <h1 className="font-display text-display">Study plan</h1>
        <p role="alert" className="text-destructive">
          {load.message}
        </p>
      </section>
    );
  }

  const { plan } = load;
  const proposed = plan.status === "proposed";

  return (
    <article className="max-w-3xl space-y-6" aria-labelledby="plan-title">
      <header className="space-y-2">
        <h1 id="plan-title" className="font-display text-display">
          Study plan
        </h1>
        <p className="text-muted-foreground">{plan.goal}</p>
        <p role="status" data-testid="plan-status" className="text-sm">
          {STATUS_TEXT[plan.status] ?? ""}
        </p>
      </header>

      {proposed ? (
        <div className="flex flex-wrap gap-3">
          <Button
            onClick={() => void act("acceptPlan")}
            disabled={pending || demo}
            title={demo ? DEMO_WRITE_TOOLTIP : undefined}
          >
            Accept
          </Button>
          <Button
            variant="outline"
            onClick={() => void act("discardPlan")}
            disabled={pending || demo}
            title={demo ? DEMO_WRITE_TOOLTIP : undefined}
          >
            Discard
          </Button>
          <Button asChild variant="outline">
            <Link href={askAgainHref(plan)}>Ask again</Link>
          </Button>
          <DemoHint />
        </div>
      ) : null}

      {actionError ? (
        <p role="alert" className="text-sm text-destructive">
          {actionError}
        </p>
      ) : null}

      {plan.status === "discarded" ? (
        <Button asChild variant="outline">
          <Link href={askAgainHref(plan)}>Ask again</Link>
        </Button>
      ) : null}

      <ol aria-label="Days" className="grid gap-4 md:grid-cols-2">
        {plan.days.map((day) => {
          const total = day.items.reduce((sum, item) => sum + item.minutes, 0);
          return (
            <li key={day.day}>
              <section
                aria-labelledby={`day-${day.day}`}
                data-testid="plan-day"
                className="h-full space-y-3 rounded-lg border border-border p-4"
              >
                <h2 id={`day-${day.day}`} className="text-base font-medium">
                  Day {day.day}
                  {day.on ? <span className="text-muted-foreground"> · {day.on}</span> : null}
                </h2>
                <p className="text-sm text-muted-foreground">About {total} min</p>
                <ul className="space-y-2">
                  {day.items.map((item, index) => (
                    <li
                      key={`${index}-${item.kind}-${item.concept_id}`}
                      className="flex items-center justify-between gap-3"
                    >
                      <span className="flex items-center gap-2">
                        <span className="rounded-full border border-border px-2 py-0.5 text-xs">
                          {kindLabel(item.kind)}
                        </span>
                        {item.name}
                      </span>
                      <span className="text-sm text-muted-foreground">{item.minutes} min</span>
                    </li>
                  ))}
                </ul>
              </section>
            </li>
          );
        })}
      </ol>
    </article>
  );
}
