import { useCallback } from "react";

import { Markdown } from "@/components/tutor/markdown";
import { RatingControls } from "@/components/tutor/rating-controls";
import { Button } from "@/components/ui/button";
import type { TutorMessage } from "@/lib/tutor/thread";

/** One message: the learner's text as typed, the tutor's as markdown. No bubble (DESIGN.md). */
export function Message({
  message,
  first,
  canRetry,
  onRetry,
}: {
  message: TutorMessage;
  /** The first tutor message of the thread carries the "AI-generated" caption. */
  first: boolean;
  canRetry: boolean;
  onRetry: () => void;
}) {
  const messageId = message.id;
  const rateable = message.status === "complete" && !message.id.startsWith("pending-");
  const analogyControls = useCallback(
    (blockId: string) => <RatingControls messageId={messageId} blockId={blockId} scope="analogy" />,
    [messageId],
  );
  if (message.role === "user") {
    return (
      <div data-testid="learner-message" className="rounded-lg bg-muted px-3 py-2 text-sm whitespace-pre-wrap break-words">
        <span className="sr-only">You: </span>
        {message.content}
      </div>
    );
  }
  const streaming = message.status === "streaming";
  return (
    <article
      data-testid="tutor-message"
      data-status={message.status}
      className="group/message space-y-2"
    >
      <span className="sr-only">Tutor: </span>
      {streaming && message.content === "" ? (
        <div aria-hidden className="h-5 w-24 animate-pulse rounded bg-muted" />
      ) : (
        <Markdown source={message.content} streaming={streaming} analogyControls={rateable ? analogyControls : undefined} />
      )}
      {rateable && <RatingControls messageId={message.id} scope="message" />}
      {first && <p className="text-xs text-muted-foreground">AI-generated</p>}
      {message.status === "failed" && (
        <div className="flex items-center gap-2" data-testid="tutor-stopped">
          <p role="alert" className="text-sm">
            The tutor stopped. Retry.
          </p>
          {canRetry && (
            <Button type="button" size="sm" variant="outline" onClick={onRetry}>
              Retry
            </Button>
          )}
        </div>
      )}
    </article>
  );
}
