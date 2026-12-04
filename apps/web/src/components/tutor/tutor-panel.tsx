"use client";

import { ArrowLeft, X } from "lucide-react";
import { useEffect, useRef } from "react";

import { Composer } from "@/components/tutor/composer";
import { Message } from "@/components/tutor/message";
import { Button } from "@/components/ui/button";
import { useOnline } from "@/hooks/use-online";
import { type Thread, useThread } from "@/lib/tutor/use-thread";

/**
 * The tutor beside the map: 440 px (520 px from 1440 px) on the right, a full-screen sheet on small
 * screens. It shows the thread the API holds and streams the reply; it decides nothing.
 */
export function TutorPanel({
  conceptId,
  name,
  onClose,
}: {
  conceptId: string;
  name: string;
  onClose: () => void;
}) {
  const panel = useRef<HTMLElement>(null);

  // Focus moves in when the panel opens. Picking another node swaps the thread, not the focus.
  useEffect(() => {
    panel.current?.focus();
  }, []);

  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape" && !event.defaultPrevented) onClose();
    };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [onClose]);

  return (
    <aside
      ref={panel}
      tabIndex={-1}
      aria-label={`Tutor: ${name}`}
      data-testid="tutor-panel"
      className="fixed inset-0 z-40 flex flex-col bg-background outline-none md:static md:z-auto md:h-full md:w-tutor-panel-width md:shrink-0 md:rounded-lg md:border md:border-border min-[1440px]:md:w-tutor-panel-width-wide"
    >
      <header className="flex items-center gap-2 border-b border-border p-3">
        <Button type="button" variant="ghost" size="icon" className="md:hidden" onClick={onClose}>
          <ArrowLeft aria-hidden />
          <span className="sr-only">Back to the map</span>
        </Button>
        <h2 className="min-w-0 flex-1 truncate font-display text-lg">{name}</h2>
        <Button type="button" variant="ghost" size="icon" className="max-md:hidden" onClick={onClose}>
          <X aria-hidden />
          <span className="sr-only">Close the tutor</span>
        </Button>
      </header>
      <TutorThread key={conceptId} conceptId={conceptId} name={name} />
    </aside>
  );
}

function TutorThread({ conceptId, name }: { conceptId: string; name: string }) {
  const thread = useThread(conceptId, name);
  const online = useOnline();
  const scroller = useRef<HTMLDivElement>(null);
  const last = thread.messages.at(-1);

  // Follow the reply while it streams.
  useEffect(() => {
    const el = scroller.current;
    if (el) el.scrollTop = el.scrollHeight;
  }, [thread.messages.length, last?.content]);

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
            <Message
              key={message.id}
              message={message}
              first={message.id === firstTutor}
              canRetry={message.id === last?.id && !thread.busy && online}
              onRetry={() => void thread.retry(message.id)}
            />
          ))}
        {thread.notice !== null && <Notice thread={thread} />}
      </div>
      {/* The finished reply is read once, not token by token. */}
      <p role="status" className="sr-only" data-testid="tutor-live">
        {finished?.content ?? ""}
      </p>
      <Composer disabled={!online || thread.phase !== "ready"} waiting={thread.busy} onSend={(text) => void thread.send(text)} />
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
