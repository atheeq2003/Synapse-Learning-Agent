"use client";

import { useEffect, useId, useRef, useState } from "react";

import { Button } from "@/components/ui/button";
import { api } from "@/lib/api";
import type { TutorQuestion } from "@/lib/tutor/thread";

type Phase = "idle" | "saving" | "graded" | "pending" | "error";

/**
 * A checked question a tutor reply asks. The learner picks one option and checks it; the answer is
 * graded by the server (the only path that records evidence). The card never shows the key, and a
 * grade that is pending says so instead of guessing.
 */
export function QuestionCard({ question }: { question: TutorQuestion }) {
  const [selected, setSelected] = useState<number | null>(null);
  const [phase, setPhase] = useState<Phase>("idle");
  const [passed, setPassed] = useState<boolean | null>(null);
  const headingId = useId();
  const groupName = useId();
  const statusRef = useRef<HTMLParagraphElement>(null);
  const alertRef = useRef<HTMLParagraphElement>(null);
  const locked = phase === "saving" || phase === "graded" || phase === "pending";

  // The check button is gone once a check is made, so focus would drop to the page. The result
  // takes focus instead; a failed save names itself the same way.
  useEffect(() => {
    if (phase === "graded" || phase === "pending") statusRef.current?.focus();
    if (phase === "error") alertRef.current?.focus();
  }, [phase]);

  async function check() {
    if (selected === null) return;
    setPhase("saving");
    const result = await api().answerQuestion(question.id, { index: selected, text: "" });
    if (!result.ok) {
      setPhase("error");
      return;
    }
    if (result.data.status === "graded") {
      setPassed(result.data.passed);
      setPhase("graded");
    } else if (result.data.status === "pending") {
      setPhase("pending");
    } else {
      setPhase("error");
    }
  }

  return (
    <section
      aria-labelledby={headingId}
      data-testid="tutor-question"
      data-phase={phase}
      className="space-y-2 rounded-lg border p-3"
    >
      <h3 id={headingId} className="text-sm font-medium">
        Check your understanding
      </h3>
      <fieldset className="space-y-1" disabled={locked}>
        <legend className="pb-1 text-sm">{question.stem}</legend>
        {question.options.map((option, index) => (
          <label key={index} className="flex items-start gap-2 text-sm">
            <input
              type="radio"
              name={groupName}
              value={index}
              checked={selected === index}
              onChange={() => setSelected(index)}
              className="mt-1"
            />
            <span>{option}</span>
          </label>
        ))}
      </fieldset>
      {!locked && (
        <Button type="button" size="sm" disabled={selected === null} onClick={() => void check()}>
          Check answer
        </Button>
      )}
      <p ref={statusRef} tabIndex={-1} role="status" className="text-sm focus:outline-none">
        {phase === "graded" && passed === true ? "Correct." : ""}
        {phase === "graded" && passed === false ? "Not quite. Your answer is recorded." : ""}
        {phase === "pending"
          ? "Grading is pending. The result is recorded when grading can run."
          : ""}
      </p>
      {phase === "error" && (
        <p ref={alertRef} tabIndex={-1} role="alert" className="text-sm focus:outline-none">
          That answer could not be saved. Choose an option and check it again.
        </p>
      )}
    </section>
  );
}
