"use client";

import { useEffect, useState } from "react";

import { AskBox } from "@/components/agents/ask-box";
import { FirstVisit } from "@/components/dashboard/first-visit";
import { GraphPanel } from "@/components/dashboard/graph-panel";
import { DemoTour } from "@/components/dashboard/demo-tour";
import { NextSteps, PendingGrades, TopicProgress } from "@/components/dashboard/dashboard-parts";
import { PlanCard } from "@/components/dashboard/plan-card";
import { StreakCounter } from "@/components/dashboard/streak-counter";
import { Button } from "@/components/ui/button";
import { type Dashboard, api } from "@/lib/api";
import { failureText } from "@/lib/messages";

type Load =
  | { kind: "loading" }
  | { kind: "error"; message: string }
  | { kind: "ready"; data: Dashboard };

/**
 * `/` once signed in: next steps and pending grades on the left, the knowledge graph on the right
 * from 768 px (below 768 px it is one column with an "Open graph" link). It renders what the API
 * sends; no state, path or due date is worked out here.
 */
export function DashboardScreen() {
  const [load, setLoad] = useState<Load>({ kind: "loading" });
  const [attempt, setAttempt] = useState(0);
  const [graphOpen, setGraphOpen] = useState(false);

  useEffect(() => {
    let live = true;
    void api()
      .dashboard()
      .then((result) => {
        if (!live) return;
        setLoad(
          result.ok
            ? { kind: "ready", data: result.data }
            : { kind: "error", message: failureText(result) },
        );
      });
    return () => {
      live = false;
    };
  }, [attempt]);

  if (load.kind === "loading") return <div aria-busy="true" className="min-h-[240px]" />;

  if (load.kind === "error") {
    return (
      <section className="max-w-xl space-y-4">
        <h1 className="font-display text-display">Dashboard</h1>
        <p role="alert" className="text-destructive">
          {load.message}
        </p>
        <Button
          variant="outline"
          onClick={() => {
            setLoad({ kind: "loading" });
            setAttempt((n) => n + 1);
          }}
        >
          Try again
        </Button>
      </section>
    );
  }

  const { data } = load;
  if (data.topics.length === 0 && data.pending_grades.length === 0) return <FirstVisit />;

  return (
    <div className="space-y-6">
      <div className="space-y-1">
        <h1 className="font-display text-display">Dashboard</h1>
        <StreakCounter />
      </div>
      <div className="grid gap-8 lg:grid-cols-2">
        <div className="space-y-8">
          <AskBox />
          <PlanCard />
          <NextSteps
            steps={data.next_steps}
            topics={data.topics}
            nextReviewAt={data.next_review_at}
          />
          <DemoTour steps={data.guided} />
          <PendingGrades grades={data.pending_grades} />
          <TopicProgress topics={data.topics} />
          <div className="md:hidden">
            <Button
              variant="outline"
              aria-expanded={graphOpen}
              aria-controls="dashboard-graph"
              onClick={() => setGraphOpen(true)}
            >
              Open graph
            </Button>
          </div>
        </div>
        <div id="dashboard-graph" className={graphOpen ? "block" : "hidden md:block"}>
          <GraphPanel clusters={data.graph} />
        </div>
      </div>
    </div>
  );
}
