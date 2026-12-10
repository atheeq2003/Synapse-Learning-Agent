"use client";

import { type ReactNode, useEffect, useRef, useState } from "react";

import { Button } from "@/components/ui/button";
import {
  type Confidence,
  LEVEL_LABEL,
  canSubmit,
  confidenceForKey,
  optionForKey,
} from "@/lib/verification/keys";
import { cn } from "@/lib/utils";

export type CheckQuestion = {
  id: string;
  level: "recall" | "apply" | "transfer";
  kind: "mcq" | "free_text";
  stem: string;
  options: readonly string[];
};

/** What the API said about a submitted answer. The card never decides it. */
export type CheckOutcome =
  | { status: "graded"; passed: boolean }
  | { status: "pending" }
  | { status: "failed" }
  | { status: "error"; message?: string };

type Props = {
  question: CheckQuestion;
  /** "Question 1 of 2". */
  position: { index: number; total: number };
  onSubmit: (answer: { index: number | null; text: string }, confidence: Confidence) => Promise<CheckOutcome>;
  onNext: () => void;
  onSkip: () => void;
  /** Shown above the question (a review puts its concept and topic here). */
  header?: ReactNode;
  /** The card's accessible name. */
  label?: string;
};

/**
 * One question at a time: level tag, options (keys 1-4) or a textarea, and a Sure / Guessing
 * toggle with nothing preselected that must be set before Submit (keys S / G). A multiple-choice
 * result shows at once; a free-text answer shows "Grading…" and then the result or "Grade
 * pending". "Skip check" is always there and changes nothing.
 */
export function CheckCard({ question, position, onSubmit, onNext, onSkip, header, label }: Props) {
  const [index, setIndex] = useState<number | null>(null);
  const [text, setText] = useState("");
  const [confidence, setConfidence] = useState<Confidence | null>(null);
  const [outcome, setOutcome] = useState<CheckOutcome | null>(null);
  const [busy, setBusy] = useState(false);
  const root = useRef<HTMLDivElement>(null);
  const nextButton = useRef<HTMLButtonElement>(null);
  const mcq = question.kind === "mcq";
  const ready = canSubmit({ index, text }, question.kind, confidence);
  const answered = outcome !== null && outcome.status !== "error";

  useEffect(() => {
    root.current?.focus();
  }, [question.id]);

  useEffect(() => {
    // After the result, Enter (or Space) on the focused button goes to the next question.
    if (answered) nextButton.current?.focus();
  }, [answered]);

  async function submit() {
    if (!ready || busy || answered || confidence === null) return;
    setBusy(true);
    try {
      setOutcome(await onSubmit({ index, text }, confidence));
    } catch {
      setOutcome({ status: "error" });
    } finally {
      setBusy(false);
    }
  }

  function onKeyDown(event: React.KeyboardEvent) {
    if (event.ctrlKey || event.metaKey || event.altKey) {
      if (event.key === "Enter" && !answered) void submit();
      return;
    }
    const typing = (event.target as HTMLElement).tagName === "TEXTAREA";
    if (event.key === "Enter") {
      if (typing) return; // a new line; Ctrl+Enter submits
      if ((event.target as HTMLElement).tagName === "BUTTON") return; // the button's own click
      event.preventDefault();
      if (answered) onNext();
      else void submit();
      return;
    }
    if (typing || answered || busy) return;
    const option = mcq ? optionForKey(event.key, question.options.length) : null;
    if (option !== null) {
      setIndex(option);
      return;
    }
    const picked = confidenceForKey(event.key);
    if (picked !== null) setConfidence(picked);
  }

  const graded = outcome?.status === "graded" ? outcome : null;
  return (
    <div
      ref={root}
      tabIndex={-1}
      role="group"
      aria-label={label ?? `Check question ${position.index} of ${position.total}`}
      data-testid="check-card"
      data-result={graded ? (graded.passed ? "correct" : "wrong") : outcome?.status}
      onKeyDown={onKeyDown}
      className={cn(
        "space-y-4 rounded-xl border bg-canvas p-4 outline-none focus-visible:ring-2 focus-visible:ring-primary",
        graded?.passed === true && "border-l-4 border-l-state-learned",
        graded?.passed === false && "border-l-4 border-l-destructive",
      )}
    >
      {header}
      <div className="flex items-center justify-between text-sm text-muted-foreground">
        <span data-testid="level-tag">{LEVEL_LABEL[question.level]}</span>
        <span>
          {position.index} of {position.total}
        </span>
      </div>
      <p className="text-base font-medium">{question.stem}</p>

      {mcq ? (
        <div role="radiogroup" aria-label="Answer options" className="space-y-2">
          {question.options.map((option, i) => (
            <button
              key={option}
              type="button"
              role="radio"
              aria-checked={index === i}
              disabled={busy || answered}
              onClick={() => setIndex(i)}
              className={cn(
                "flex w-full items-start gap-3 rounded-lg border px-3 py-2 text-left text-sm focus-visible:outline-2 focus-visible:outline-primary disabled:opacity-100",
                index === i ? "border-primary bg-primary/10" : "border-border hover:bg-muted",
              )}
            >
              <kbd className="rounded border border-border px-1.5 text-xs text-muted-foreground">{i + 1}</kbd>
              <span>{option}</span>
            </button>
          ))}
        </div>
      ) : (
        <textarea
          aria-label="Your answer"
          value={text}
          onChange={(event) => setText(event.target.value)}
          disabled={busy || answered}
          rows={4}
          className={cn(
            "w-full rounded-lg border border-border bg-background p-3 text-sm",
            outcome?.status === "pending" && "border-dotted border-muted-foreground",
          )}
        />
      )}

      <div role="group" aria-label="How sure are you?" className="inline-flex rounded-full border border-border p-0.5">
        {(["sure", "guessing"] as const).map((value) => (
          <button
            key={value}
            type="button"
            aria-pressed={confidence === value}
            disabled={busy || answered}
            onClick={() => setConfidence(value)}
            className={cn(
              "rounded-full px-3 py-1 text-sm focus-visible:outline-2 focus-visible:outline-primary",
              confidence === value ? "bg-muted font-medium" : "text-muted-foreground",
            )}
          >
            {value === "sure" ? "Sure" : "Guessing"}
            <kbd className="ml-2 text-xs">{value === "sure" ? "S" : "G"}</kbd>
          </button>
        ))}
      </div>

      <p role="status" aria-live="polite" data-testid="check-result" className="min-h-5 text-sm">
        {busy && !mcq && "Grading…"}
        {graded && (graded.passed ? "Correct." : "Not quite.")}
        {outcome?.status === "pending" && "Grade pending. We'll grade this when the tutor is back."}
        {outcome?.status === "failed" && "This answer could not be graded."}
        {outcome?.status === "error" && (outcome.message ?? "That did not go through. Try again.")}
      </p>

      <div className="flex items-center justify-between gap-2">
        <Button type="button" variant="ghost" size="sm" onClick={onSkip}>
          Skip check
        </Button>
        {answered ? (
          <Button ref={nextButton} type="button" onClick={onNext} data-testid="check-next">
            {position.index === position.total ? "Finish" : "Next"}
          </Button>
        ) : (
          <Button type="button" onClick={() => void submit()} disabled={!ready || busy} data-testid="check-submit">
            Submit
          </Button>
        )}
      </div>
    </div>
  );
}
