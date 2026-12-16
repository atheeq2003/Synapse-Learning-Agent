"use client";

import { DEMO_WRITE_TOOLTIP } from "@/lib/demo";
import { useIsDemo } from "@/components/demo-context";
import { Check, Circle } from "lucide-react";
import { useEffect, useId, useRef, useState } from "react";

import { Button } from "@/components/ui/button";
import { type ExplainBackOut, api } from "@/lib/api";
import { failureText } from "@/lib/messages";
import {
  RESULT_LABEL,
  askAboutPoint,
  missedPoints,
  promptFor,
  refusalHint,
  wordCountText,
} from "@/lib/explain-back/explain-back";

type Props = {
  conceptId: string;
  conceptName: string;
  /** Leave the panel. */
  onClose: () => void;
  /** The API recorded an explanation and the concept's state moved: the map should load again
   * once the learner leaves the panel. */
  onRecorded: () => void;
  /** "Ask the tutor about this": the question goes into the tutor's composer. */
  onAskTutor?: (question: string) => void;
};

/**
 * "Explain it back": a textarea with the prompt and a word count. A one-word or empty answer is
 * refused here with a hint and nothing is sent. The feedback is a checklist of key points (covered,
 * missed, misconception), with "Ask the tutor about this" on the missed ones. It shows no score:
 * the API decides every state, and the map is loaded again only once it has recorded the answer.
 */
export function ExplainBackPanel({ conceptId, conceptName, onClose, onRecorded, onAskTutor }: Props) {
  const demo = useIsDemo();
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);
  const [hint, setHint] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [feedback, setFeedback] = useState<ExplainBackOut | null>(null);
  // One key per text: a retry of the same text reuses it, so a lost response cannot record a
  // second grade. Editing the text drops the key.
  const keyRef = useRef<string | null>(null);
  const textId = useId();
  const hintId = useId();
  const firstField = useRef<HTMLTextAreaElement>(null);
  const feedbackHeading = useRef<HTMLHeadingElement>(null);

  // Focus moves with the screen: into the answer box when it opens, onto the checklist when the
  // feedback replaces it, and back into the box on "Try again".
  useEffect(() => {
    if (feedback !== null) feedbackHeading.current?.focus();
    else firstField.current?.focus();
  }, [feedback]);

  async function submit() {
    if (busy) return;
    const refused = refusalHint(text);
    setHint(refused);
    setError(null);
    if (refused !== null) return; // no request for a refused answer
    keyRef.current ??= crypto.randomUUID();
    setBusy(true);
    const result = await api().explainBack(conceptId, text.trim(), keyRef.current);
    setBusy(false);
    if (result.ok) setFeedback(result.data);
    else setError(failureText(result));
  }

  const missed = feedback === null ? [] : missedPoints(feedback.points);

  return (
    <section
      aria-label={`Explain ${conceptName}`}
      data-testid="explain-back-panel"
      className="space-y-3 rounded-xl border border-border bg-canvas p-4"
    >
      <div className="flex items-center justify-between gap-2">
        <h3 ref={feedbackHeading} tabIndex={-1} className="text-sm font-medium focus:outline-none">
          Explain it back
        </h3>
        <Button type="button" variant="ghost" size="sm" onClick={onClose}>
          Close
        </Button>
      </div>

      {feedback === null ? (
        <form
          className="space-y-2"
          onSubmit={(event) => {
            event.preventDefault();
            void submit();
          }}
        >
          <label htmlFor={textId} className="block text-sm">
            {promptFor(conceptName)}
          </label>
          <textarea
            ref={firstField}
            id={textId}
            rows={5}
            maxLength={2000}
            value={text}
            disabled={busy}
            aria-describedby={hintId}
            onChange={(event) => {
              keyRef.current = null;
              setText(event.target.value);
            }}
            className="w-full resize-y rounded-md border border-input bg-background px-3 py-2 text-sm focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary disabled:opacity-60"
          />
          <div id={hintId} className="flex items-center justify-between gap-2 text-xs text-muted-foreground">
            <span role={hint === null ? undefined : "alert"}>{hint ?? ""}</span>
            <span data-testid="explain-back-count">{wordCountText(text)}</span>
          </div>
          <Button type="submit" disabled={busy || demo} title={demo ? DEMO_WRITE_TOOLTIP : undefined}>
            {busy ? "Checking…" : "Check my explanation"}
          </Button>
          {busy && <p role="status">Checking your explanation. Nothing has changed yet.</p>}
          {error !== null && <p role="alert">{error}</p>}
        </form>
      ) : (
        <div className="space-y-3">
          <ul aria-label="Key points" className="space-y-2">
            {feedback.points.map((point) => (
              <li key={point.key_point_id} data-result={point.result} className="flex items-start gap-2 text-sm">
                {point.result === "covered" ? (
                  <Check aria-hidden className="mt-0.5 size-4 shrink-0 text-state-learned" />
                ) : (
                  <Circle aria-hidden className="mt-0.5 size-4 shrink-0 text-muted-foreground" />
                )}
                <div className="min-w-0 flex-1 space-y-1">
                  <p>
                    <span className="sr-only">{RESULT_LABEL[point.result]}: </span>
                    {point.text}
                  </p>
                  {point.result === "misconception" && (
                    <span className="inline-flex rounded-full border border-misconception px-2 py-0.5 text-xs text-misconception">
                      Misconception
                    </span>
                  )}
                  {point.result === "missed" && onAskTutor !== undefined && (
                    <Button
                      type="button"
                      variant="link"
                      size="sm"
                      className="h-auto p-0"
                      onClick={() => onAskTutor(askAboutPoint(conceptName, point.text))}
                    >
                      Ask the tutor about this
                    </Button>
                  )}
                </div>
              </li>
            ))}
          </ul>
          {missed.length > 0 && <p className="text-xs text-muted-foreground">{missed.length} to review.</p>}
          {feedback.changed && <p role="status">Your map will show the new state when you leave this panel.</p>}
          <div className="flex flex-wrap gap-2">
            <Button
              type="button"
              variant="outline"
              size="sm"
              onClick={() => {
                keyRef.current = null;
                setFeedback(null);
                setText("");
              }}
            >
              Try again
            </Button>
            <Button
              type="button"
              variant="ghost"
              size="sm"
              onClick={() => {
                if (feedback.changed) onRecorded();
                onClose();
              }}
            >
              Done
            </Button>
          </div>
        </div>
      )}
    </section>
  );
}
