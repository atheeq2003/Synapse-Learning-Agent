"use client";

import { useEffect, useState } from "react";

import { CheckCard, type CheckOutcome } from "@/components/check/check-card";
import { StateChip } from "@/components/states/state-chip";
import { Button } from "@/components/ui/button";
import { type QuickCheckOut, api } from "@/lib/api";
import { failureText } from "@/lib/messages";
import {
  QUICK_POLL_MS,
  announcement,
  progressText,
} from "@/lib/quick-check/quick-check";
import { type Confidence, LEVEL_LABEL } from "@/lib/verification/keys";

type Props = {
  conceptName: string;
  /** The check as the panel opened it. */
  check: QuickCheckOut;
  /** Every view the check has been in, so the panel that opened it can follow it. */
  onView: (view: QuickCheckOut) => void;
  /** The check reached its end (finished or skipped) and the learner has seen the result. */
  onEnd: (view: QuickCheckOut) => void;
  /** "Check me" again, after the summary. */
  onAgain: () => void;
  onOpenScore?: () => void;
};

/**
 * A quick check, one question at a time: "2 of 4", level tags, the same card as a verification.
 * A result shows at once (MCQ is graded in code); "Next" moves on. The summary lists each
 * question's result, the state chip now and "Why this score?". A state that moved gets one
 * announcement. "Skip check" is always there and keeps what was graded.
 */
export function QuickCheckPanel({ conceptName, check, onView, onEnd, onAgain, onOpenScore }: Props) {
  const [view, setView] = useState(check);
  // The view after the last answer, held back until "Next" so its result stays on screen.
  const [latest, setLatest] = useState<QuickCheckOut | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    onView(view);
  }, [view, onView]);

  // "Preparing questions": ask again until the concept has enough checked questions.
  useEffect(() => {
    if (view.status !== "preparing") return;
    const timer = setInterval(() => {
      void api()
        .quickCheck(view.id)
        .then((result) => {
          if (result.ok) setView(result.data);
        });
    }, QUICK_POLL_MS);
    return () => clearInterval(timer);
  }, [view.status, view.id]);

  const open = view.questions.find((q) => q.passed === null);
  const ended = view.status === "done" || view.status === "dropped";

  async function submit(
    question: QuickCheckOut["questions"][number],
    answer: { index: number | null; text: string },
    confidence: Confidence,
  ): Promise<CheckOutcome> {
    if (answer.index === null) return { status: "error", message: "Choose an answer." };
    const result = await api().answerQuickCheck(
      view.id,
      question.id,
      answer.index,
      confidence === "sure" ? "sure" : "unsure",
    );
    if (!result.ok) return { status: "error", message: failureText(result) };
    setLatest(result.data.check);
    return { status: "graded", passed: result.data.passed };
  }

  function next() {
    if (latest === null) return;
    setView(latest);
    setLatest(null);
    if (latest.status === "done") onEnd(latest);
  }

  async function skip() {
    const result = await api().dropQuickCheck(view.id);
    if (!result.ok) {
      setError(failureText(result));
      return;
    }
    setLatest(null);
    setView(result.data);
    onEnd(result.data);
  }

  return (
    <section aria-label={`Quick check for ${conceptName}`} data-testid="quick-check" className="space-y-3">
      <div className="flex items-center justify-between gap-2">
        <h3 className="text-sm font-medium">
          Quick check
          {view.total > 0 && !ended && (
            <span data-testid="quick-check-progress" className="ml-2 font-normal text-muted-foreground">
              {progressText(view.position, view.total)}
            </span>
          )}
        </h3>
        {!ended && (
          <Button type="button" variant="ghost" size="sm" onClick={() => void skip()}>
            Skip check
          </Button>
        )}
      </div>

      {view.status === "preparing" && <p role="status">Preparing questions…</p>}

      {!ended && open !== undefined && (
        <CheckCard
          key={open.id}
          question={open}
          position={{ index: view.position, total: view.total }}
          onSubmit={(answer, confidence) => submit(open, answer, confidence)}
          onNext={next}
          onSkip={() => void skip()}
        />
      )}

      {view.status === "done" && (
        <div className="space-y-3">
          <p role="status">Check finished.</p>
          <Summary view={view} />
          {view.changed && (
            <p role="status" data-testid="state-announcement" className="font-medium">
              {announcement(conceptName, view.state, view.score)}
            </p>
          )}
          <div className="flex flex-wrap items-center gap-2">
            <StateChip
              state={view.state}
              score={view.score}
              onOpenScore={onOpenScore}
              testId="quick-check-state"
            />
            {onOpenScore !== undefined && (
              <Button type="button" variant="link" size="sm" onClick={onOpenScore}>
                Why this score?
              </Button>
            )}
          </div>
        </div>
      )}

      {view.status === "dropped" && (
        <div className="space-y-3">
          <p role="status">Check skipped. Answers you already gave stay; the rest added nothing.</p>
          <Summary view={view} />
          {view.changed && (
            <p role="status" data-testid="state-announcement" className="font-medium">
              {announcement(conceptName, view.state, view.score)}
            </p>
          )}
          <div className="flex flex-wrap items-center gap-2">
            <StateChip
              state={view.state}
              score={view.score}
              onOpenScore={onOpenScore}
              testId="quick-check-state"
            />
            {onOpenScore !== undefined && (
              <Button type="button" variant="link" size="sm" onClick={onOpenScore}>
                Why this score?
              </Button>
            )}
          </div>
        </div>
      )}

      {ended && (
        <Button type="button" variant="outline" size="sm" onClick={onAgain}>
          Check me again
        </Button>
      )}

      {error !== null && <p role="alert">{error}</p>}
    </section>
  );
}

/** Each question with its level and result. A question that was never answered says so. */
function Summary({ view }: { view: QuickCheckOut }) {
  return (
    <ol data-testid="quick-check-results" className="space-y-1 text-sm">
      {view.questions.map((question, index) => (
        <li key={question.id} className="flex items-center gap-2">
          <span className="text-muted-foreground">
            {index + 1}. {LEVEL_LABEL[question.level]}
          </span>
          <span>
            {question.passed === null ? "Not answered" : question.passed ? "Correct" : "Incorrect"}
          </span>
        </li>
      ))}
    </ol>
  );
}
