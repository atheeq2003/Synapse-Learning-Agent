"use client";

import { ArrowLeft, X } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";

import { RefreshOffer } from "@/components/refresh/refresh-offer";
import { ScoreExplainer } from "@/components/score/score-explainer";
import { StateChip } from "@/components/states/state-chip";
import { Composer } from "@/components/tutor/composer";
import { Message } from "@/components/tutor/message";
import { ReducedModeNote } from "@/components/tutor/reduced-mode-note";
import { Button } from "@/components/ui/button";
import { useOnline } from "@/hooks/use-online";
import type { ConceptState } from "@/lib/states";
import { type TutorRelate } from "@/lib/tutor/thread";
import { type Thread, useThread } from "@/lib/tutor/use-thread";

/** A question for the message box, for one concept. `seq` changes with each new draft. */
export type TutorDraft = { text: string; seq: number; conceptId: string };

/**
 * A familiar concept opened from a relate callout, shown in this panel in place of the concept the
 * map is on. `fromConceptId` says which concept the callout was on: the view ends when the map moves.
 */
type AnchorView = TutorRelate & { fromConceptId: string; name: string };

/**
 * The tutor beside the map: 440 px (520 px from 1440 px) on the right, a full-screen sheet on small
 * screens. It shows the thread the API holds and streams the reply; it decides nothing.
 */
export function TutorPanel({
  conceptId,
  name,
  onClose,
  state,
  misconception,
  score,
  explaining = false,
  onExplain,
  focusMessage = null,
  draft = null,
  topicId = null,
  onRefreshed,
}: {
  conceptId: string;
  name: string;
  onClose: () => void;
  /** The concept's state for the header chip; no chip without it. */
  state?: ConceptState;
  misconception?: boolean;
  score?: number | null;
  /** True while the score explainer is open in place of the thread. */
  explaining?: boolean;
  onExplain?: (open: boolean, messageId?: string) => void;
  /** A message to bring into view, once the thread has it. */
  focusMessage?: string | null;
  /** Text for the message box (not sent): the learner reviews it and sends it. */
  draft?: TutorDraft | null;
  /** The topic the map is on, so a familiar concept of another topic can be named. */
  topicId?: string | null;
  /** A refresh offer moved a state: the map loads again when the panel is left. */
  onRefreshed?: () => void;
}) {
  const panel = useRef<HTMLElement>(null);
  const [anchor, setAnchor] = useState<AnchorView | null>(null);
  const shown = anchor !== null && anchor.fromConceptId === conceptId ? anchor : null;
  const headerName = shown?.name ?? name;
  // Each finished reply makes the header read the usage again (a reply can pass the soft cap).
  const [replies, setReplies] = useState(0);
  const replyDone = useCallback(() => setReplies((count) => count + 1), []);

  // Focus moves in when the panel opens. Picking another node swaps the thread, not the focus.
  // The explainer, when the panel opens with it, has already taken focus: leave it there.
  useEffect(() => {
    if (!panel.current?.contains(document.activeElement)) panel.current?.focus();
  }, []);

  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (event.key !== "Escape" || event.defaultPrevented) return;
      // One level at a time: the explainer closes before the panel does.
      if (explaining) onExplain?.(false);
      else onClose();
    };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [onClose, explaining, onExplain]);

  return (
    <aside
      ref={panel}
      tabIndex={-1}
      aria-label={`Tutor: ${headerName}`}
      data-testid="tutor-panel"
      className="fixed inset-0 z-40 flex flex-col bg-background outline-none md:absolute md:inset-y-0 md:left-auto md:right-0 md:z-10 md:w-[60%] md:rounded-lg md:border md:border-border lg:static lg:z-auto lg:h-full lg:w-tutor-panel-width lg:shrink-0 wide:w-tutor-panel-width-wide"
    >
      <header className="flex items-center gap-2 border-b border-border p-3">
        <Button type="button" variant="ghost" size="icon" className="md:hidden" onClick={onClose}>
          <ArrowLeft aria-hidden />
          <span className="sr-only">Back to the map</span>
        </Button>
        <div className="min-w-0 flex-1">
          <h2 className="truncate font-display text-lg">{headerName}</h2>
          {shown !== null && shown.topicName !== null && shown.topicId !== topicId && (
            <p data-testid="tutor-anchor-topic" className="truncate text-xs text-muted-foreground">
              in {shown.topicName}
            </p>
          )}
          <ReducedModeNote refreshKey={replies} />
        </div>
        {state !== undefined && shown === null && (
          <StateChip
            state={state}
            misconception={misconception}
            score={score}
            onOpenScore={onExplain && (() => onExplain(true))}
            testId="tutor-state-chip"
          />
        )}
        <Button type="button" variant="ghost" size="icon" className="max-md:hidden" onClick={onClose}>
          <X aria-hidden />
          <span className="sr-only">Close the tutor</span>
        </Button>
      </header>
      {explaining && (
        <div className="min-h-0 flex-1 overflow-y-auto p-4">
          <ScoreExplainer
            conceptId={conceptId}
            name={name}
            onClose={() => {
              onExplain?.(false);
              panel.current?.focus();
            }}
            onOpenMessage={(messageId) => onExplain?.(false, messageId)}
          />
        </div>
      )}
      {/* The thread stays mounted behind the explainer, so a reply keeps streaming. */}
      <div className={explaining ? "hidden" : "flex min-h-0 flex-1 flex-col"}>
        {/* One offer per visit: it stays mounted behind a relate view or the explainer, only hidden. */}
        <div hidden={shown !== null}>
          <RefreshOffer
            key={conceptId}
            conceptId={conceptId}
            onRefreshed={onRefreshed}
            onLeave={() => panel.current?.focus()}
          />
        </div>
        {shown !== null && (
          <div data-testid="tutor-back-bar" className="border-b border-border px-3 py-2">
            <Button
              type="button"
              variant="ghost"
              size="sm"
              onClick={() => {
                // The button unmounts with the familiar thread: focus goes back to the panel.
                setAnchor(null);
                panel.current?.focus();
              }}
            >
              <ArrowLeft aria-hidden />
              Back to {name}
            </Button>
          </div>
        )}
        <TutorThread
          key={shown?.conceptId ?? conceptId}
          conceptId={shown?.conceptId ?? conceptId}
          name={headerName}
          focusMessage={explaining ? null : (shown?.messageId ?? focusMessage)}
          highlight={shown !== null}
          draft={shown === null && draft?.conceptId === conceptId ? draft : null}
          onOpenRelate={(relate) =>
            setAnchor({ ...relate, fromConceptId: conceptId, name: relate.conceptName })
          }
          onReplyDone={replyDone}
        />
      </div>
    </aside>
  );
}

function TutorThread({
  conceptId,
  name,
  focusMessage,
  highlight,
  draft,
  onOpenRelate,
  onReplyDone,
}: {
  conceptId: string;
  name: string;
  focusMessage: string | null;
  /** True for a message opened from a relate callout: it is marked, as well as brought into view. */
  highlight: boolean;
  draft: TutorDraft | null;
  onOpenRelate: (relate: TutorRelate) => void;
  /** Called when a reply stops streaming (or fails). */
  onReplyDone: () => void;
}) {
  const thread = useThread(conceptId, name);
  const online = useOnline();
  const scroller = useRef<HTMLDivElement>(null);
  const last = thread.messages.at(-1);
  const wasBusy = useRef(thread.busy);
  useEffect(() => {
    if (wasBusy.current && !thread.busy) onReplyDone();
    wasBusy.current = thread.busy;
  }, [thread.busy, onReplyDone]);

  // Follow the reply while it streams.
  useEffect(() => {
    const el = scroller.current;
    if (el) el.scrollTop = el.scrollHeight;
  }, [thread.messages.length, last?.content]);

  // A "source message" link: bring that message into view. Declared after the follow effect, so
  // it wins when the thread has just loaded.
  useEffect(() => {
    if (focusMessage === null || thread.phase !== "ready") return;
    const target = scroller.current?.querySelector<HTMLElement>(`[data-message-id="${CSS.escape(focusMessage)}"]`);
    target?.scrollIntoView?.({ block: "start" });
    target?.focus();
  }, [focusMessage, thread.phase]);

  const firstTutor = thread.messages.find((m) => m.role === "assistant")?.id;
  const finished = thread.messages.find((m) => m.id === thread.finished);

  return (
    <>
      {!online && (
        <p role="status" data-testid="offline-banner" className="bg-notice px-3 py-2 text-sm text-notice-foreground">
          You are offline. You can read the thread; sending is off until you reconnect.
        </p>
      )}
      <div
        ref={scroller}
        role="region"
        aria-label="Conversation"
        aria-busy={thread.busy}
        data-testid="tutor-messages"
        className="min-h-0 flex-1 space-y-4 overflow-y-auto p-4"
      >
        {thread.phase === "loading" && <Skeleton />}
        {thread.phase === "unavailable" && (
          <p role="alert">The tutor could not open this concept. Close the panel and try again.</p>
        )}
        {thread.phase === "ready" &&
          thread.messages.map((message) => (
            <div
              key={message.id}
              data-message-id={message.id}
              data-highlighted={highlight && message.id === focusMessage ? "true" : undefined}
              tabIndex={-1}
              className="rounded-md data-[highlighted=true]:bg-muted data-[highlighted=true]:p-2"
            >
              <Message
                message={message}
                first={message.id === firstTutor}
                canRetry={message.id === last?.id && !thread.busy && online}
                onRetry={() => void thread.retry(message.id)}
                onOpenRelate={onOpenRelate}
                onDismissRelate={thread.dismissRelate}
              />
            </div>
          ))}
        {thread.notice !== null && <Notice thread={thread} />}
      </div>
      {/* The finished reply is read once, not token by token. */}
      <p role="status" className="sr-only" data-testid="tutor-live">
        {finished?.content ?? ""}
      </p>
      <Composer
        disabled={!online || thread.phase !== "ready"}
        waiting={thread.busy}
        onSend={(text) => void thread.send(text)}
        draft={draft}
      />
    </>
  );
}

function Notice({ thread }: { thread: Thread }) {
  return (
    <p role="alert" className="text-sm">
      {thread.notice}
    </p>
  );
}

function Skeleton() {
  return (
    <div aria-hidden data-testid="tutor-skeleton" className="space-y-4">
      {[0, 1, 2].map((i) => (
        <div key={i} className="space-y-2">
          <div className="h-4 w-11/12 animate-pulse rounded bg-muted" />
          <div className="h-4 w-4/5 animate-pulse rounded bg-muted" />
        </div>
      ))}
      <span className="sr-only">Loading the thread</span>
    </div>
  );
}
