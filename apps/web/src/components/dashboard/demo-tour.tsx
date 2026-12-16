import Link from "next/link";

import type { GuidedStep } from "@/lib/api";
import { conceptHref } from "@/lib/dashboard/dashboard";

/** The words on each guided card. The concept name comes from the API; the rest is fixed copy. */
export function guidedTitle(step: GuidedStep): string {
  if (step.kind === "refresh")
    return `See a weak-prerequisite refresh (${step.concept_name})`;
  return "See a relate explanation (RNN → earlier thread)";
}

/**
 * The demo account's two guided cards. The API sends them only to the demo account, so for any
 * other learner nothing is drawn. Each card opens its concept on its topic's map.
 */
export function DemoTour({ steps }: { steps: GuidedStep[] }) {
  if (steps.length === 0) return null;
  return (
    <section aria-labelledby="demo-tour-title" className="space-y-3">
      <h2 id="demo-tour-title" className="text-lg font-medium">
        Guided tour
      </h2>
      <ul className="space-y-3">
        {steps.map((step) => (
          <li key={step.kind}>
            <Link
              href={conceptHref(step.topic_id, step.concept_id)}
              className="block rounded-md border border-border p-4 hover:bg-muted focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring"
            >
              {guidedTitle(step)}
            </Link>
          </li>
        ))}
      </ul>
    </section>
  );
}
