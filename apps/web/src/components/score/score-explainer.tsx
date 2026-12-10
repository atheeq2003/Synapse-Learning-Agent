"use client";

import { X } from "lucide-react";
import Link from "next/link";
import { Fragment, useEffect, useRef, useState } from "react";

import { MisconceptionPill } from "@/components/states/state-chip";
import { Button } from "@/components/ui/button";
import { type ScoreEvent, type ScoreExplanation, api } from "@/lib/api";
import { failureText } from "@/lib/messages";
import { scoreText } from "@/lib/states";
import { cn } from "@/lib/utils";

export const CLEAR_FLAG_TEXT = "Answer a question on this point correctly to clear it.";

const dateFormat = new Intl.DateTimeFormat("en", { dateStyle: "medium" });

/** The words for one kind of evidence. A chat signal is named as the weak evidence it is. */
export function signalLabel(event: Pick<ScoreEvent, "signal" | "passed">): string {
  switch (event.signal) {
    case "self_report":
      return event.passed ? "You said you know this" : "You said you don't know this";
    case "check_answer":
      return "Check question";
    case "probe_answer":
      return "Probe question";
    case "inferred_pass":
      return "Passed a concept that builds on it";
    case "chat_signal":
      return "Chat signal (weak)";
    case "downstream_mistake":
      return "Mistake on a concept that builds on it";
    case "review":
      return "Review";
    case "quick_check":
      return "Quick check";
    case "explain_back":
      return "Explain it back";
  }
}

/** "+0.12" or "−0.08": always with its sign, so colour is never the only signal. */
export function effectText(event: Pick<ScoreEvent, "effect" | "raised">): string {
  return `${event.raised ? "+" : "\u2212"}${scoreText(Math.abs(event.effect))}`;
}

/**
 * The evidence that changed a score, in the order the API sends it (newest first). A tutor message
 * is a link into its thread; a check opens to show the question that was asked.
 */
export function ScoreTable({
  conceptId,
  events,
  onOpenMessage,
}: {
  conceptId: string;
  events: readonly ScoreEvent[];
  /** Set where the thread is already on screen: show the message there instead of navigating. */
  onOpenMessage?: (messageId: string) => void;
}) {
  const [open, setOpen] = useState<number | null>(null);
  if (events.length === 0) {
    return <p className="text-sm text-muted-foreground">Nothing has changed this score yet.</p>;
  }
  const link = "text-primary underline-offset-4 hover:underline focus-visible:outline-2 focus-visible:outline-ring";
  return (
    <table className="w-full border-collapse text-left text-sm">
      <caption className="sr-only">Evidence that changed this score, newest first</caption>
      <thead>
        <tr className="border-b border-border text-muted-foreground">
          <th scope="col" className="py-2 pr-2 font-medium">Date</th>
          <th scope="col" className="py-2 pr-2 font-medium">Signal</th>
          <th scope="col" className="py-2 pr-2 text-right font-medium">Effect</th>
          <th scope="col" className="py-2 font-medium">Source</th>
        </tr>
      </thead>
      <tbody>
        {events.map((event, index) => {
          const source = event.source;
          const expanded = open === index;
          return (
            <Fragment key={`${event.occurred_at}-${index}`}>
              <tr className="border-b border-border align-top" data-testid="score-event">
                <td className="whitespace-nowrap py-2 pr-2 font-mono text-score">
                  <time dateTime={event.occurred_at}>{dateFormat.format(new Date(event.occurred_at))}</time>
                </td>
                <td className="py-2 pr-2">{signalLabel(event)}</td>
                <td
                  data-testid="score-effect"
                  className={cn("py-2 pr-2 text-right font-mono text-score", event.raised ? "text-state-learned-text" : "text-misconception")}
                >
                  {effectText(event)}
                </td>
                <td className="py-2">
                  {source?.kind === "message" ? (
                    <Link
                      href={`/topics/${source.topic_id}?concept=${conceptId}&message=${source.message_id}`}
                      className={link}
                      onClick={(click) => {
                        if (onOpenMessage === undefined) return;
                        click.preventDefault();
                        onOpenMessage(source.message_id);
                      }}
                    >
                      Message
                    </Link>
                  ) : source?.kind === "check" ? (
                    <button type="button" className={link} aria-expanded={expanded} onClick={() => setOpen(expanded ? null : index)}>
                      Check
                    </button>
                  ) : (
                    <>
                      <span aria-hidden>–</span>
                      <span className="sr-only">No source</span>
                    </>
                  )}
                </td>
              </tr>
              {expanded && source?.kind === "check" && (
                <tr className="border-b border-border">
                  <td colSpan={4} className="py-2" data-testid="score-check">
                    <p className="break-words">{source.question}</p>
                    <p className="text-muted-foreground">
                      {source.answered_correctly ? "You answered correctly." : "You answered incorrectly."}
                    </p>
                  </td>
                </tr>
              )}
            </Fragment>
          );
        })}
      </tbody>
    </table>
  );
}

/**
 * "Why this score?" for one concept. It shows what the API sends: the score, each effect and the
 * config version the rules ran under. `Esc` or Close goes back.
 */
export function ScoreExplainer({
  conceptId,
  name,
  onClose,
  onOpenMessage,
}: {
  conceptId: string;
  name: string;
  onClose: () => void;
  onOpenMessage?: (messageId: string) => void;
}) {
  const [loaded, setLoaded] = useState<{ id: string; data: ScoreExplanation | null; error: string | null } | null>(null);
  const section = useRef<HTMLElement>(null);

  useEffect(() => {
    section.current?.focus();
  }, [conceptId]);

  useEffect(() => {
    let live = true;
    void api()
      .conceptScore(conceptId)
      .then((result) => {
        if (!live) return;
        setLoaded(
          result.ok
            ? { id: conceptId, data: result.data, error: null }
            : { id: conceptId, data: null, error: failureText(result) },
        );
      });
    return () => {
      live = false;
    };
  }, [conceptId]);

  // An answer for another concept is not shown while this one loads.
  const current = loaded?.id === conceptId ? loaded : null;
  const data = current?.data ?? null;
  return (
    <section
      ref={section}
      tabIndex={-1}
      aria-label={`Why this score: ${name}`}
      data-testid="score-explainer"
      className="space-y-3 outline-none"
      onKeyDown={(event) => {
        if (event.key !== "Escape") return;
        event.preventDefault();
        onClose();
      }}
    >
      <div className="flex items-center justify-between gap-2">
        <h3 className="min-w-0 font-display text-lg">Why this score?</h3>
        <Button type="button" variant="ghost" size="icon" onClick={onClose}>
          <X aria-hidden />
          <span className="sr-only">Close the score explainer</span>
        </Button>
      </div>
      {current === null && <p aria-busy="true" className="text-muted-foreground">Loading the evidence…</p>}
      {current?.error != null && <p role="alert">{current.error}</p>}
      {data !== null && (
        <>
          <p className="font-mono text-2xl" data-testid="score-value">
            <span className="sr-only">{name}, score </span>
            {scoreText(data.score)}
          </p>
          {data.misconception && (
            <p className="flex flex-wrap items-center gap-2 text-sm" data-testid="score-flag">
              <MisconceptionPill />
              {CLEAR_FLAG_TEXT}
            </p>
          )}
          <ScoreTable conceptId={data.concept_id} events={data.events} onOpenMessage={onOpenMessage} />
          <p className="text-xs text-muted-foreground" data-testid="score-config">
            Config version <span className="font-mono">{data.config_version}</span>
          </p>
        </>
      )}
    </section>
  );
}
