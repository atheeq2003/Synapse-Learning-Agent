"use client";

import { DemoHint, useIsDemo } from "@/components/demo-context";
import { DEMO_WRITE_TOOLTIP } from "@/lib/demo";
import { useCallback, useEffect, useRef, useState } from "react";

import { CheckCard, type CheckOutcome } from "@/components/check/check-card";
import { ExplainBackPanel } from "@/components/explain-back/explain-back-panel";
import { QuickCheckPanel } from "@/components/quick-check/quick-check-panel";
import { StateChip } from "@/components/states/state-chip";
import { Button } from "@/components/ui/button";
import { type QuickCheckOut, type VerificationOut, api } from "@/lib/api";
import { failureText } from "@/lib/messages";
import { arrivalFor } from "@/lib/quick-check/quick-check";
import type { ConceptState } from "@/lib/states";

export type PanelConcept = {
  ref: string;
  name: string;
  conceptId: string;
  state: ConceptState;
  misconception?: boolean;
  /** The score the API sent, when there is one to show. */
  score?: number | null;
};

/** A know or don't-know request from the node menu or a key: the panel runs it once. */
export type PanelAction = { ref: string; kind: "know" | "dontKnow" };

type Phase =
  | { kind: "idle" }
  | { kind: "starting" }
  | { kind: "verification"; verification: VerificationOut }
  | { kind: "quick"; check: QuickCheckOut }
  | { kind: "explain" }
  | { kind: "done" }
  | { kind: "dropped" };

/** How often a "Preparing questions" verification asks the API again (ms). */
export const PREPARE_POLL_MS = 2000;

/**
 * Actions on one concept: "I know this" (K) starts a 2-question verification, "I don't know this"
 * (U) puts it back on the path. It shows what the API sends and asks the page to reload the map
 * when the API may have changed a state; it never decides one.
 */
export function ConceptPanel({
  concept,
  onChip,
  onChanged,
  onClose,
  onOpenScore,
  onArrive,
  onAskTutor,
  onMoreDepth,
  action,
  onActionDone,
}: {
  concept: PanelConcept;
  /** The words for the concept's chip ("Preparing questions", "Verifying"), or null. */
  onChip: (ref: string, chip: string | null) => void;
  /** The API may have changed a state: load the map again. */
  onChanged: () => void;
  onClose: () => void;
  /** "Why this score?": the chip was clicked. */
  onOpenScore?: () => void;
  /** A quick check moved this concept's state: the map shows it (a Learned or Fading arrival). */
  onArrive?: (ref: string, state: ConceptState) => void;
  /** "Ask the tutor about this": the question goes into the tutor panel's message box. */
  onAskTutor?: (question: string) => void;
  /** "More depth": adds the basics under this concept (the children stream onto the map). */
  onMoreDepth?: () => void;
  /** A request from the node menu or a key, for this concept. */
  action?: PanelAction | null;
  /** Called as the panel takes the request, so the page can clear it. */
  onActionDone?: () => void;
}) {
  const demo = useIsDemo();
  const [phase, setPhase] = useState<Phase>({ kind: "idle" });
  const [error, setError] = useState<string | null>(null);
  // Questions the learner moved past while their grade is still pending.
  const [moved, setMoved] = useState<ReadonlySet<string>>(new Set());
  const phaseRef = useRef(phase);
  useEffect(() => {
    phaseRef.current = phase;
  });
  // "Skip check" while the start request is still running: drop the check when it answers.
  const cancelStart = useRef(false);
  const { ref } = concept;
  // The panel goes away when another node is picked or the page is left: end an open check and
  // clear its chip, as Close does.
  const leaving = useRef({ onChip, onChanged, ref });
  useEffect(() => {
    leaving.current = { onChip, onChanged, ref };
  });
  // A quick check that moved a state reloads the map when the learner leaves the panel: a reload
  // resets the map, and the summary must stay on screen until then.
  const reloadPending = useRef(false);
  useEffect(
    () => () => {
      const open = phaseRef.current;
      if (open.kind === "quick" && (open.check.status === "active" || open.check.status === "preparing")) {
        // Leaving mid-check ends it here. A state the answers already moved still reloads the map.
        void api()
          .dropQuickCheck(open.check.id)
          .then((result) => {
            if (reloadPending.current || (result.ok && result.data.changed)) leaving.current.onChanged();
            reloadPending.current = false;
          });
        return;
      }
      if (reloadPending.current) leaving.current.onChanged();
      if (open.kind !== "verification") return;
      leaving.current.onChip(leaving.current.ref, null);
      void api().dropVerification(open.verification.id);
    },
    [],
  );

  const show = useCallback(
    (verification: VerificationOut) => {
      onChip(ref, verification.chip);
      if (verification.status === "done") {
        setPhase({ kind: "done" });
        onChanged();
      } else if (verification.status === "dropped") {
        setPhase({ kind: "dropped" });
      } else {
        setPhase({ kind: "verification", verification });
      }
    },
    [onChip, onChanged, ref],
  );

  const know = useCallback(async () => {
    if (phaseRef.current.kind === "starting" || phaseRef.current.kind === "verification") return;
    setError(null);
    setMoved(new Set());
    cancelStart.current = false;
    setPhase({ kind: "starting" });
    const result = await api().knowThis(concept.conceptId);
    if (result.ok && cancelStart.current) {
      void api().dropVerification(result.data.id);
      return;
    }
    if (result.ok) show(result.data);
    else {
      setPhase({ kind: "idle" });
      setError(failureText(result));
    }
  }, [concept.conceptId, show]);

  const checkMe = useCallback(async () => {
    if (phaseRef.current.kind === "starting" || phaseRef.current.kind === "verification") return;
    setError(null);
    cancelStart.current = false;
    setPhase({ kind: "starting" });
    const result = await api().startQuickCheck(concept.conceptId);
    if (result.ok && cancelStart.current) {
      void api().dropQuickCheck(result.data.id);
      return;
    }
    if (result.ok) setPhase({ kind: "quick", check: result.data });
    else {
      setPhase({ kind: "idle" });
      setError(failureText(result));
    }
  }, [concept.conceptId]);

  // The quick check reports each view so the unmount above drops the right check.
  const onQuickView = useCallback((check: QuickCheckOut) => {
    setPhase((current) => (current.kind === "quick" ? { kind: "quick", check } : current));
  }, []);

  // The check ended: when its state moved, the node arrives now and the map is loaded again when
  // the learner leaves this panel.
  const onQuickEnd = useCallback(
    (check: QuickCheckOut) => {
      if (!check.changed) return;
      const arrival = arrivalFor(check.state);
      if (arrival !== null) onArrive?.(ref, check.state);
      reloadPending.current = true;
    },
    [onArrive, ref],
  );

  // "Explain it back": the map loads again when the learner leaves the panel after a recorded
  // explanation moved the state, as a quick check does.
  const openExplain = useCallback(() => {
    setError(null);
    setPhase({ kind: "explain" });
  }, []);
  const onExplainRecorded = useCallback(() => {
    reloadPending.current = true;
  }, []);
  const closeExplain = useCallback(() => {
    setPhase({ kind: "idle" });
    if (reloadPending.current) {
      reloadPending.current = false;
      onChanged();
    }
  }, [onChanged]);

  const dontKnow = useCallback(async () => {
    setError(null);
    const open = phaseRef.current;
    const result = await api().dontKnowThis(concept.conceptId);
    if (!result.ok) {
      setError(failureText(result));
      return;
    }
    if (open.kind === "verification") onChip(ref, null);
    setPhase({ kind: "idle" });
    onChanged();
  }, [concept.conceptId, onChanged, onChip, ref]);

  const skip = useCallback(async () => {
    const open = phaseRef.current;
    if (open.kind === "starting") {
      cancelStart.current = true;
      setPhase({ kind: "dropped" });
      return;
    }
    if (open.kind !== "verification") return;
    const result = await api().dropVerification(open.verification.id);
    if (!result.ok) {
      setError(failureText(result));
      return;
    }
    onChip(ref, null);
    setPhase({ kind: "dropped" });
  }, [onChip, ref]);

  // K and U act on the selected concept, unless the learner is typing.
  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      const target = event.target as HTMLElement | null;
      if (event.ctrlKey || event.metaKey || event.altKey) return;
      if (target && /^(input|textarea|select)$/i.test(target.tagName)) return;
      if (phaseRef.current.kind === "verification" || phaseRef.current.kind === "quick") return; // the check card owns the keys
      if (phaseRef.current.kind === "explain") return; // the explanation panel owns the keys
      const key = event.key.toLowerCase();
      if (key === "k") void know();
      if (key === "u") void dontKnow();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [know, dontKnow]);

  // The latest know and don't-know, for the request effect below (which must run once per request).
  const latestActions = useRef({ know, dontKnow });
  useEffect(() => {
    latestActions.current = { know, dontKnow };
  });
  // The request already taken: Strict Mode runs an effect twice on mount, and the request must act once.
  const taken = useRef<PanelAction | null>(null);
  useEffect(() => {
    if (action === null || action === undefined || action.ref !== ref || taken.current === action) return;
    taken.current = action;
    onActionDone?.();
    // The same keys-off rule as the window listener: a check or an explanation owns the keys.
    const busy = phaseRef.current.kind;
    if (busy === "verification" || busy === "quick" || busy === "explain") return;
    if (action.kind === "know") void latestActions.current.know();
    else void latestActions.current.dontKnow();
    // Runs once per request object; the callbacks are read through the ref above.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [action]);

  // "Preparing questions": ask again until the API has two checked questions.
  const preparing = phase.kind === "verification" && phase.verification.status === "preparing";
  const verificationId = phase.kind === "verification" ? phase.verification.id : null;
  useEffect(() => {
    if (!preparing || verificationId === null) return;
    const timer = setInterval(() => {
      void api()
        .verification(verificationId)
        .then((result) => {
          if (result.ok) show(result.data);
        });
    }, PREPARE_POLL_MS);
    return () => clearInterval(timer);
  }, [preparing, verificationId, show]);

  // The learner's confidence goes with the answer: a wrong answer tagged Sure opens a
  // misconception flag on the question's key points.
  async function submit(
    question: VerificationOut["questions"][number],
    answer: { index: number | null; text: string },
    confidence: "sure" | "guessing",
  ): Promise<CheckOutcome> {
    const result = await api().answerQuestion(
      question.id,
      answer,
      undefined,
      confidence === "sure" ? "sure" : "unsure",
    );
    if (!result.ok) return { status: "error", message: failureText(result) };
    const { status, passed } = result.data;
    if (status === "graded") return { status, passed: passed === true };
    return { status };
  }

  async function next(verification: VerificationOut, passedId: string) {
    setMoved((seen) => new Set(seen).add(passedId));
    const result = await api().verification(verification.id);
    if (result.ok) show(result.data);
    else setError(failureText(result));
  }

  async function close() {
    if (phase.kind === "verification") await skip();
    if (phase.kind === "quick" && (phase.check.status === "active" || phase.check.status === "preparing")) {
      // Ended here: mark it so the unmount does not drop it or reload the map a second time.
      phaseRef.current = { kind: "dropped" };
      setPhase({ kind: "dropped" });
      const result = await api().dropQuickCheck(phase.check.id);
      if (result.ok) onQuickEnd(result.data);
    }
    if (reloadPending.current) {
      reloadPending.current = false;
      onChanged();
    }
    onClose();
  }

  const verification = phase.kind === "verification" ? phase.verification : null;
  const open = verification?.questions.filter((q) => !q.answered) ?? [];
  const current = open.find((q) => !moved.has(q.id));
  const total = verification?.questions.length ?? 2;
  return (
    <section
      aria-label={`Actions for ${concept.name}`}
      data-testid="concept-panel"
      className="space-y-3 rounded-xl border border-border bg-canvas p-4"
    >
      <div className="flex items-center justify-between gap-2">
        <div className="flex flex-wrap items-center gap-2">
          <h2 className="font-display text-lg">{concept.name}</h2>
          <StateChip
            state={concept.state}
            misconception={concept.misconception}
            score={concept.score}
            onOpenScore={onOpenScore}
            testId="panel-state-chip"
          />
        </div>
        <Button type="button" variant="ghost" size="sm" onClick={() => void close()}>
          Close
        </Button>
      </div>
      {(phase.kind === "idle" || phase.kind === "dropped" || phase.kind === "done") && (
        <div className="flex flex-wrap items-center gap-2">
          <DemoHint />
          <Button
            type="button"
            variant="default"
            size="sm"
            disabled={demo}
            title={demo ? DEMO_WRITE_TOOLTIP : undefined}
            onClick={() => void checkMe()}
          >
            Check me
          </Button>
          <Button
            type="button"
            variant="outline"
            size="sm"
            disabled={demo}
            title={demo ? DEMO_WRITE_TOOLTIP : undefined}
            onClick={() => void know()}
          >
            I know this <kbd className="text-xs">K</kbd>
          </Button>
          <Button
            type="button"
            variant="outline"
            size="sm"
            disabled={demo}
            title={demo ? DEMO_WRITE_TOOLTIP : undefined}
            onClick={() => void dontKnow()}
          >
            I don&apos;t know this <kbd className="text-xs">U</kbd>
          </Button>
          <Button type="button" variant="outline" size="sm" onClick={openExplain}>
            Explain it back
          </Button>
          {onMoreDepth && (
            <Button type="button" variant="outline" size="sm" onClick={onMoreDepth}>
              More depth
            </Button>
          )}
        </div>
      )}
      {phase.kind === "explain" && (
        <ExplainBackPanel
          key={concept.conceptId}
          conceptId={concept.conceptId}
          conceptName={concept.name}
          onClose={closeExplain}
          onRecorded={onExplainRecorded}
          onAskTutor={onAskTutor}
        />
      )}
      {phase.kind === "quick" && (
        <QuickCheckPanel
          key={phase.check.id}
          conceptName={concept.name}
          check={phase.check}
          onView={onQuickView}
          onEnd={onQuickEnd}
          onAgain={() => void checkMe()}
          onOpenScore={onOpenScore}
        />
      )}
      {phase.kind === "starting" && (
        <div className="flex items-center gap-2">
          <p role="status">Starting…</p>
          <Button type="button" variant="ghost" size="sm" onClick={() => void skip()}>
            Skip check
          </Button>
        </div>
      )}
      {phase.kind === "done" && <p role="status">Check finished. Your map is up to date.</p>}
      {phase.kind === "dropped" && <p role="status">Check skipped. Nothing changed.</p>}
      {error !== null && <p role="alert">{error}</p>}
      {verification !== null && (
        <div className="space-y-3">
          <h3 className="text-sm font-medium">Quick proof: 2 questions</h3>
          <p data-testid="concept-chip" className="text-sm text-muted-foreground">
            {verification.chip}
          </p>
          {verification.status === "preparing" && (
            <Button type="button" variant="ghost" size="sm" onClick={() => void skip()}>
              Skip check
            </Button>
          )}
          {verification.status === "verifying" && current === undefined && (
            <>
              <p role="status">Your answers are waiting to be graded. Nothing has changed yet.</p>
              <Button type="button" variant="ghost" size="sm" onClick={() => void skip()}>
                Skip check
              </Button>
            </>
          )}
          {current !== undefined && (
            <CheckCard
              key={current.id}
              question={current}
              position={{ index: verification.questions.findIndex((q) => q.id === current.id) + 1, total }}
              onSubmit={(answer, confidence) => submit(current, answer, confidence)}
              onNext={() => void next(verification, current.id)}
              onSkip={() => void skip()}
            />
          )}
        </div>
      )}
    </section>
  );
}
