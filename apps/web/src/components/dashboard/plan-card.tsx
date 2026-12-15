"use client";

import { useEffect, useState } from "react";

import Link from "next/link";

import { type CurrentPlan, api } from "@/lib/api";

/**
 * The day of the accepted study plan to do now, under the home page's next steps. It shows what the
 * plan says and changes nothing. It is left out when no plan is accepted, when no day of it falls
 * from today on, or when the plan cannot be loaded; the rest of the page is unaffected.
 */
export function PlanCard() {
  const [current, setCurrent] = useState<CurrentPlan | null>(null);

  useEffect(() => {
    let live = true;
    void api()
      .currentPlan()
      .then((result) => {
        if (live && result.ok && result.data) setCurrent(result.data);
      });
    return () => {
      live = false;
    };
  }, []);

  const day = current?.next_day;
  if (!current || !day) return null;
  const total = day.items.reduce((sum, item) => sum + item.minutes, 0);

  return (
    <section aria-labelledby="plan-card-title" data-testid="plan-card" className="space-y-3">
      <h2 id="plan-card-title" className="text-lg font-medium">
        Today in your plan
      </h2>
      <p className="text-muted-foreground">
        Day {day.day} of {current.plan.days.length}, about {total} min{" "}
        <Link href={`/plans/${current.plan.id}`} className="underline">
          Open plan
        </Link>
      </p>
      <ul className="space-y-2">
        {day.items.map((item) => (
          <li key={item.concept_id} className="flex justify-between gap-3">
            <span>
              {kindLabel(item.kind)}: {item.name}
            </span>
            <span className="text-muted-foreground">{item.minutes} min</span>
          </li>
        ))}
      </ul>
    </section>
  );
}

/** "Learn" or "Review": the kind of a plan item, in words. */
export function kindLabel(kind: string): string {
  return kind === "review" ? "Review" : "Learn";
}
