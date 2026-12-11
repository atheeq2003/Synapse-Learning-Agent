import Link from "next/link";

import { StateChip } from "@/components/states/state-chip";
import { ProgressBar } from "@/components/topics/progress-bar";
import { Button } from "@/components/ui/button";
import type { Dashboard, NextStep, PendingGrade } from "@/lib/api";
import { actionText, conceptHref, stepHref, topicHref } from "@/lib/dashboard/dashboard";

type Topic = Dashboard["topics"][number];

/** The next-step cards: the review card when reviews are due, then one card per active topic. */
export function NextSteps({
  steps,
  topics,
  nextReviewAt,
}: {
  steps: NextStep[];
  topics: Topic[];
  nextReviewAt: string | null;
}) {
  return (
    <section aria-labelledby="next-steps-title" className="space-y-3">
      <h2 id="next-steps-title" className="text-lg font-medium">
        Next steps
      </h2>
      {steps.length === 0 ? (
        <p className="text-muted-foreground">
          Nothing to study right now.
          {nextReviewAt ? ` Next review ${weekday(nextReviewAt)}.` : ""}
        </p>
      ) : (
        <ul className="space-y-3">
          {steps.map((step) => (
            <li key={`${step.kind}-${step.topic_id ?? "due"}-${step.concept_id ?? "due"}`}>
              <StepCard step={step} topicName={topicName(topics, step.topic_id)} />
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}

function StepCard({ step, topicName }: { step: NextStep; topicName: string | null }) {
  const href = stepHref(step);
  const review = step.kind === "review";
  return (
    <div className="flex items-center justify-between gap-4 rounded-md border border-border p-4">
      <div className="min-w-0 space-y-1">
        <p className="truncate font-medium">{review ? "Due reviews" : step.concept_name}</p>
        <p className="truncate text-sm text-muted-foreground">
          {review ? "Most overdue first" : topicName}
        </p>
        {!review && step.state ? <StateChip state={step.state} /> : null}
      </div>
      {href !== null ? (
        <Button asChild size="sm" className="shrink-0">
          <Link href={href}>{actionText(step)}</Link>
        </Button>
      ) : null}
    </div>
  );
}

/** Answers that wait for a grade. They count for nothing until they are graded. */
export function PendingGrades({ grades }: { grades: PendingGrade[] }) {
  if (grades.length === 0) return null;
  return (
    <section aria-labelledby="grades-title" className="space-y-3">
      <h2 id="grades-title" className="text-lg font-medium">
        Waiting for grades
      </h2>
      <ul className="space-y-2">
        {grades.map((grade) => (
          <li
            key={grade.id}
            className="flex items-center justify-between gap-4 rounded-md border border-dashed border-border p-3"
          >
            <span className="min-w-0 truncate">{grade.concept_name}</span>
            <span className="flex shrink-0 items-center gap-3 text-sm text-muted-foreground">
              Grade pending
              {grade.topic_id !== null && grade.concept_id !== null ? (
                <Link
                  href={conceptHref(grade.topic_id, grade.concept_id)}
                  className="text-foreground underline underline-offset-4"
                >
                  Open
                </Link>
              ) : null}
            </span>
          </li>
        ))}
      </ul>
    </section>
  );
}

/** Each topic with its segmented progress bar; a click opens the topic's map. */
export function TopicProgress({ topics }: { topics: Topic[] }) {
  if (topics.length === 0) return null;
  return (
    <section aria-labelledby="topics-progress-title" className="space-y-3">
      <h2 id="topics-progress-title" className="text-lg font-medium">
        Your topics
      </h2>
      <ul className="space-y-3">
        {topics.map((topic) => (
          <li key={topic.topic_id}>
            <Link
              href={topicHref(topic.topic_id)}
              className="block space-y-3 rounded-md border border-border p-4 hover:bg-muted focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring"
            >
              <span className="block font-medium">{topic.name}</span>
              {topic.map_ready ? (
                <ProgressBar counts={topic.counts} />
              ) : (
                <span className="block text-sm text-muted-foreground">
                  The map is still being built.
                </span>
              )}
            </Link>
          </li>
        ))}
      </ul>
    </section>
  );
}

function topicName(topics: Topic[], topicId: string | null): string | null {
  if (topicId === null) return null;
  return topics.find((topic) => topic.topic_id === topicId)?.name ?? null;
}

/** The day of the week a review falls due, in the reader's time zone. */
export function weekday(iso: string): string {
  return new Date(iso).toLocaleDateString(undefined, { weekday: "long" });
}
