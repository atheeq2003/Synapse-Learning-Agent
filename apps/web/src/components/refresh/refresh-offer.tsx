"use client";

import { useEffect, useRef, useState } from "react";

import { CheckCard, type CheckOutcome } from "@/components/check/check-card";
import { StateChip } from "@/components/states/state-chip";
import { Button } from "@/components/ui/button";
import { type RefreshOffer, type ReviewItem, api } from "@/lib/api";
import { failureText } from "@/lib/messages";
import { STATE_LABEL } from "@/lib/states";

type Offer = NonNullable<RefreshOffer["offer"]>;

type Phase =
  | { kind: "loading" }
  | { kind: "offer"; offer: Offer }
  | { kind: "reviewing"; offer: Offer; item: ReviewItem }
  | { kind: "refreshed"; offer: Offer }
  | { kind: "over" };

/**
 * The refresh offer at the top of the tutor panel, for one concept visit: a weak direct prerequisite
 * is offered a single review before the concept starts. "Refresh first" runs that review here, then
 * the card goes away and the panel is the concept again. "Skip" ends it and changes nothing. The
 * first explanation streams below the card either way. The API picks the prerequisite and grades
 * the answer; this component only shows what the API sends.
 */
export function RefreshOffer({
  conceptId,
  onRefreshed,
  onLeave,
}: {
  conceptId: string;
  /** A refresh moved a state: the map loads again when the learner leaves the panel. */
  onRefreshed?: () => void;
  /** The card went away: focus goes back to the panel, not to the page. */
  onLeave?: () => void;
}) {
  const [phase, setPhase] = useState<Phase>({ kind: "loading" });
  const [error, setError] = useState<string | null>(null);
  const refreshed = useRef(false);
  const notify = useRef(onRefreshed);
  const leave = useRef(onLeave);
  const done = useRef<HTMLElement>(null);
  useEffect(() => {
    notify.current = onRefreshed;
    leave.current = onLeave;
  });

  // Once the review is finished its card is gone: the note says so and takes focus.
  useEffect(() => {
    if (phase.kind === "refreshed") done.current?.focus();
  }, [phase.kind]);

  function dismiss() {
    setPhase({ kind: "over" });
    leave.current?.();
  }

  useEffect(() => {
    let live = true;
    void api()
      .refreshOffer(conceptId)
      .then((result) => {
        if (!live) return;
        setPhase(result.ok && result.data.offer ? { kind: "offer", offer: result.data.offer } : { kind: "over" });
      });
    return () => {
      live = false;
    };
  }, [conceptId]);

  // The map reloads once the panel is left (or the concept changes), never while the card is open.
  useEffect(
    () => () => {
      if (refreshed.current) notify.current?.();
    },
    [],
  );

  async function refreshFirst(offer: Offer) {
    setError(null);
    const result = await api().refreshReview(offer.concept_id);
    if (!result.ok) {
      setError(failureText(result));
      return;
    }
    if (result.data.item === null) {
      // Nothing can be served now (the review came due elsewhere, or is waiting): no card.
      dismiss();
      return;
    }
    setPhase({ kind: "reviewing", offer, item: result.data.item });
  }

  function finish(offer: Offer) {
    refreshed.current = true;
    setPhase({ kind: "refreshed", offer });
  }

  if (phase.kind === "loading" || phase.kind === "over") return null;

  if (phase.kind === "offer") {
    const { offer } = phase;
    return (
      <section
        aria-label="Refresh offer"
        data-testid="refresh-offer"
        className="m-3 space-y-3 rounded-lg border border-border border-l-4 border-l-state-fading bg-canvas p-4"
      >
        <div className="flex flex-wrap items-center gap-2">
          <p className="text-sm">
            {`${offer.name} is ${STATE_LABEL[offer.state]}. Refresh it first? About 2 minutes.`}
          </p>
          <StateChip state={offer.state} testId="refresh-offer-chip" />
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <Button type="button" variant="default" size="sm" onClick={() => void refreshFirst(offer)}>
            Refresh first
          </Button>
          <Button type="button" variant="ghost" size="sm" onClick={dismiss}>
            Skip
          </Button>
        </div>
        {error !== null && <p role="alert">{error}</p>}
      </section>
    );
  }

  if (phase.kind === "reviewing") {
    const { offer, item } = phase;
    const outcome = async (
      answer: { index: number | null; text: string },
      confidence: "sure" | "guessing",
    ): Promise<CheckOutcome> => {
      const result = await api().answerReview(
        offer.concept_id,
        item.question.id,
        answer,
        confidence === "sure" ? "sure" : "unsure",
      );
      if (!result.ok) return { status: "error", message: failureText(result) };
      const { status, passed } = result.data;
      if (status === "graded") return { status, passed: passed === true };
      return { status };
    };
    return (
      <section data-testid="refresh-review" className="m-3 space-y-2 rounded-lg border border-border bg-canvas p-4">
        <CheckCard
          key={item.question.id}
          label={`Refresh of ${offer.name}`}
          question={item.question}
          position={{ index: 1, total: 1 }}
          onSubmit={outcome}
          onNext={() => finish(offer)}
          onSkip={dismiss}
          header={<h3 className="text-sm font-medium">{`Refresh: ${offer.name}`}</h3>}
        />
      </section>
    );
  }

  return (
    <section
      ref={done}
      tabIndex={-1}
      data-testid="refresh-done"
      className="m-3 rounded-lg border border-border bg-canvas p-4 focus:outline-none"
    >
      <p role="status" className="text-sm">
        {`Refreshed ${phase.offer.name}. Back to the concept.`}
      </p>
    </section>
  );
}
