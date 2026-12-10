"use client";

import Link from "next/link";
import { type ReactNode, useCallback, useEffect, useState } from "react";

import { CheckCard, type CheckOutcome } from "@/components/check/check-card";
import { SignedInPage } from "@/components/signed-in-page";
import { Button } from "@/components/ui/button";
import { api, type ReviewItem, type ReviewSession } from "@/lib/api";
import {
  dueHeadline,
  gradingNote,
  lastReviewedText,
  nothingDueText,
  readyLaterText,
  stateChangeText,
  weekdayOf,
} from "@/lib/review/review";
import { type ConceptState } from "@/lib/states";

/** `/review`: the due reviews in one short session. The API picks the reviews and grades them; this
 * screen only shows what it sent and what each answer said. */
export function ReviewScreen() {
  return (
    <SignedInPage>
      <ReviewSessionView />
    </SignedInPage>
  );
}

/** What one answered review said: the state it started in and the state the API gives now. */
type Answered = {
  conceptId: string;
  name: string;
  start: ConceptState;
  end: ConceptState;
  status: "graded" | "pending" | "failed";
};

type Load =
  | { kind: "loading" }
  | { kind: "error" }
  | { kind: "ready"; session: ReviewSession };

export function ReviewSessionView() {
  const [load, setLoad] = useState<Load>({ kind: "loading" });
  const [index, setIndex] = useState(0);
  const [answers, setAnswers] = useState<Answered[]>([]);
  const [nextDueAt, setNextDueAt] = useState<string | null | undefined>(undefined);

  useEffect(() => {
    let live = true;
    void api()
      .reviewSession()
      .then((result) => {
        if (!live) return;
        setLoad(result.ok ? { kind: "ready", session: result.data } : { kind: "error" });
      });
    return () => {
      live = false;
    };
  }, []);

  const session = load.kind === "ready" ? load.session : null;
  const items = session?.items ?? [];
  const finished = session !== null && items.length > 0 && index >= items.length;

  // The summary's next due date is read once the session ends, after its last grade.
  useEffect(() => {
    if (!finished) return;
    let live = true;
    void api()
      .reviewSummary()
      .then((result) => {
        if (live) setNextDueAt(result.ok ? result.data.next_due_at : null);
      });
    return () => {
      live = false;
    };
  }, [finished]);

  const submitFor = useCallback(
    (item: ReviewItem) =>
      async (
        answer: { index: number | null; text: string },
        confidence: "sure" | "guessing",
      ): Promise<CheckOutcome> => {
        const result = await api().answerReview(
          item.concept_id,
          item.question.id,
          answer,
          confidence === "sure" ? "sure" : "unsure",
        );
        if (!result.ok) return { status: "error" };
        const { status, passed, state } = result.data;
        setAnswers((previous) => [
          ...previous,
          {
            conceptId: item.concept_id,
            name: item.concept_name,
            start: item.start_state,
            end: state,
            status,
          },
        ]);
        return status === "graded"
          ? { status: "graded", passed: passed === true }
          : { status };
      },
    [],
  );

  if (load.kind === "loading") {
    return <div aria-busy="true" className="min-h-dvh bg-canvas" />;
  }
  if (load.kind === "error" || session === null) {
    return (
      <div className="mx-auto max-w-[768px] p-6">
        <p role="alert">Reviews could not be loaded. Try again in a moment.</p>
      </div>
    );
  }

  if (session.due_total === 0) {
    return (
      <Page heading="Review">
        <p data-testid="review-empty" className="text-base">
          {nothingDueText(session.next_due_at)}
        </p>
        <BackToDashboard />
      </Page>
    );
  }

  if (items.length === 0) {
    return (
      <Page heading="Review">
        <p className="text-base">{dueHeadline(session.due_total, session.cap)}</p>
        <p className="text-sm text-muted-foreground">
          {readyLaterText(session.left_out)}
        </p>
        <GradingNote session={session} />
        <BackToDashboard />
      </Page>
    );
  }

  if (finished) {
    return (
      <Summary
        answers={answers}
        leftOut={session.left_out}
        nextDueAt={nextDueAt}
      />
    );
  }

  const item = items[index];
  if (item === undefined) {
    return (
      <Summary answers={answers} leftOut={session.left_out} nextDueAt={nextDueAt} />
    );
  }
  return (
    <Page heading="Review">
      <p className="text-sm text-muted-foreground">
        {dueHeadline(session.due_total, session.cap)}
      </p>
      <GradingNote session={session} />
      <CheckCard
        key={item.question.id}
        label={`Review of ${item.concept_name}`}
        question={item.question}
        position={{ index: index + 1, total: items.length }}
        onSubmit={submitFor(item)}
        onNext={() => setIndex((i) => i + 1)}
        onSkip={() => setIndex((i) => i + 1)}
        header={
          <div className="space-y-1">
            <h2 className="text-lg font-semibold">{item.concept_name}</h2>
            <p className="text-sm text-muted-foreground">
              {item.topic_name ?? "No topic"} · {lastReviewedText(item.last_reviewed_days_ago)}
            </p>
          </div>
        }
      />
    </Page>
  );
}

function GradingNote({ session }: { session: ReviewSession }) {
  const note = gradingNote(session.grading_available, session.grading_resets_on);
  return note === null ? null : (
    <p role="note" className="text-sm text-muted-foreground">
      {note}
    </p>
  );
}

function Summary({
  answers,
  leftOut,
  nextDueAt,
}: {
  answers: Answered[];
  leftOut: number;
  nextDueAt: string | null | undefined;
}) {
  const graded = answers.filter((a) => a.status === "graded");
  const pending = answers.length - graded.length;
  const changes = graded.filter((a) => a.start !== a.end);
  return (
    <Page heading="Session done">
      <p className="text-base" data-testid="review-count">
        {graded.length} reviewed
      </p>
      {pending > 0 && (
        <p className="text-sm text-muted-foreground">
          {pending} {pending === 1 ? "answer is" : "answers are"} waiting for grading.
        </p>
      )}
      {changes.length > 0 && (
        <ul aria-label="State changes" className="space-y-1 text-sm">
          {changes.map((a) => (
            <li key={`${a.conceptId}-${a.start}-${a.end}`}>
              {stateChangeText(a.name, a.start, a.end)}
            </li>
          ))}
        </ul>
      )}
      {leftOut > 0 && <p className="text-sm text-muted-foreground">{readyLaterText(leftOut)}</p>}
      {nextDueAt !== undefined && (
        <p className="text-sm">
          {nextDueAt === null
            ? "No review is scheduled yet."
            : `Next review ${weekdayOf(nextDueAt)}.`}
        </p>
      )}
      <BackToDashboard />
    </Page>
  );
}

function Page({ heading, children }: { heading: string; children: ReactNode }) {
  return (
    <div className="mx-auto max-w-[768px] space-y-4 p-6">
      <h1 className="text-2xl font-semibold">{heading}</h1>
      {children}
    </div>
  );
}

function BackToDashboard() {
  return (
    <Button asChild>
      <Link href="/">Back to dashboard</Link>
    </Button>
  );
}
