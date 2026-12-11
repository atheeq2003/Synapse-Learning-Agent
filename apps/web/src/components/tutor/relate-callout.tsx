"use client";

import { ThumbsDown } from "lucide-react";
import { useRef, useState } from "react";

import { Button } from "@/components/ui/button";
import { api } from "@/lib/api";
import { failureText } from "@/lib/messages";
import type { TutorRelate } from "@/lib/tutor/thread";
import { newKey } from "@/lib/tutor/use-rating";

/**
 * A reply's relate callout: "Builds on: {concept}", with a learned-green left border. The name opens
 * the familiar concept's thread at the message it was learned in. "Not helpful" is stored like the
 * other ratings and hides the callout; that concept is not used again for this learner.
 */
export function RelateCallout({
  messageId,
  relate,
  onOpen,
  onDismissed,
}: {
  messageId: string;
  relate: TutorRelate;
  onOpen: (relate: TutorRelate) => void;
  onDismissed: () => void;
}) {
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  // A failed request keeps its key, so a retry that did commit is not written twice.
  const key = useRef<string | null>(null);
  const root = useRef<HTMLDivElement>(null);

  const notHelpful = async () => {
    if (saving) return;
    setSaving(true);
    setError(null);
    key.current ??= newKey();
    const result = await api().relateFeedback(messageId, { idempotencyKey: key.current });
    setSaving(false);
    if (result.ok) {
      // The callout unmounts with its button: keep focus on the reply it belonged to, not the page.
      const reply = root.current?.closest<HTMLElement>("[data-message-id]");
      onDismissed();
      reply?.focus();
      return;
    }
    setError(failureText(result));
  };

  return (
    <div
      ref={root}
      data-testid="relate-callout"
      className="flex flex-wrap items-center gap-2 border-l-4 border-l-state-learned pl-3 text-sm"
    >
      <button
        type="button"
        onClick={() => onOpen(relate)}
        className="rounded-sm text-left font-medium underline-offset-4 hover:underline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring pointer-coarse:min-h-11"
      >
        Builds on: {relate.conceptName}
      </button>
      <Button
        type="button"
        size="sm"
        variant="ghost"
        disabled={saving}
        onClick={() => void notHelpful()}
        className="h-8 gap-1 px-2 text-xs pointer-coarse:h-11"
      >
        <ThumbsDown aria-hidden className="size-3.5" />
        Not helpful
      </Button>
      {error !== null && (
        <span role="alert" className="text-xs text-destructive">
          {error}
        </span>
      )}
    </div>
  );
}
