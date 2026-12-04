"use client";

import { useRef, useState } from "react";

import { CheckCard, type CheckOutcome } from "@/components/check/check-card";
import { Button } from "@/components/ui/button";
import { type ProbeOut, api } from "@/lib/api";
import { failureText } from "@/lib/messages";
import { type Settled, currentItem, settledBetween } from "@/lib/probe/probe";

/**
 * The 60-second check, one question at a time in the check card. After each answer it asks the API
 * what changed and tells the page which concepts the pass proved or the fail opened, so the map
 * can show it at once. It never decides a state.
 */
export function ProbePanel({
  initial,
  onSettled,
  onFinished,
}: {
  initial: ProbeOut;
  /** The API says a question settled: these concepts were proved, those were opened. */
  onSettled: (settled: Settled) => void;
  /** The probe ended (all asked, or skipped). */
  onFinished: () => void;
}) {
  const [probe, setProbe] = useState(initial);
  // The newest view, applied when the learner moves on, so the result stays on screen until then.
  const fresh = useRef(initial);
  const [error, setError] = useState<string | null>(null);
  const current = currentItem(probe);
  const total = probe.items.length;

  async function submit(answer: { index: number | null; text: string }): Promise<CheckOutcome> {
    if (current?.question == null) return { status: "error" };
    const result = await api().answerQuestion(current.question.id, answer, probe.id);
    if (!result.ok) return { status: "error", message: failureText(result) };
    const { status, passed } = result.data;
    if (status !== "graded") return { status };
    const after = await api().probe(probe.id);
    if (after.ok) {
      onSettled(settledBetween(fresh.current, after.data));
      fresh.current = after.data;
    }
    return { status, passed: passed === true };
  }

  function next() {
    setProbe(fresh.current);
    if (fresh.current.status !== "active" || currentItem(fresh.current) === undefined) onFinished();
  }

  async function skip() {
    const result = await api().dropProbe(probe.id);
    if (!result.ok) {
      setError(failureText(result));
      return;
    }
    onFinished();
  }

  if (current?.question == null) return null;
  const position = probe.items.findIndex((item) => item.concept_id === current.concept_id) + 1;
  return (
    <section
      aria-label="60-second check"
      data-testid="probe-panel"
      className="space-y-3 rounded-xl border border-border bg-canvas p-4"
    >
      <div className="flex items-center justify-between gap-2">
        <h2 className="font-display text-lg">60-second check</h2>
        <Button type="button" variant="ghost" size="sm" onClick={() => void skip()}>
          Skip check
        </Button>
      </div>
      {error !== null && <p role="alert">{error}</p>}
      <CheckCard
        key={current.question.id}
        question={current.question}
        position={{ index: position, total }}
        onSubmit={(answer) => submit(answer)}
        onNext={next}
        onSkip={() => void skip()}
      />
    </section>
  );
}
