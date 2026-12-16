"use client";

import { ThumbsDown, ThumbsUp } from "lucide-react";

import { useIsDemo } from "@/components/demo-context";
import { DEMO_WRITE_TOOLTIP } from "@/lib/demo";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";
import { type RatingValue, useRating } from "@/lib/tutor/use-rating";

// Tailwind reads these class names as written, so each scope spells out its own.
const REVEAL = {
  message:
    "group-hover/message:opacity-100 group-focus-within/message:opacity-100",
  analogy:
    "group-hover/analogy:opacity-100 group-focus-within/analogy:opacity-100",
} as const;

const CHOICES: readonly { value: RatingValue; label: string; Icon: typeof ThumbsUp }[] = [
  { value: "helpful", label: "Helpful", Icon: ThumbsUp },
  { value: "not_helpful", label: "Not helpful", Icon: ThumbsDown },
];

/**
 * Helpful / not helpful for a finished tutor message (`blockId` null) or one analogy block in it.
 * Shown on hover and on keyboard focus of its parent, and always on touch screens; it never hides
 * while it holds a choice, a confirmation or an error. The buttons stay in the tab order while
 * faded out, so focusing one reveals the group.
 */
export function RatingControls({
  messageId,
  blockId = null,
  scope,
}: {
  messageId: string;
  blockId?: string | null;
  scope: keyof typeof REVEAL;
}) {
  const rating = useRating(messageId, blockId);
  const demo = useIsDemo();
  const subject = blockId === null ? "explanation" : "analogy";
  const shown = rating.phase !== "idle";
  return (
    <div
      data-testid={blockId === null ? "rating-message" : "rating-analogy"}
      data-shown={shown}
      className={cn(
        "flex flex-wrap items-center gap-1 opacity-0 transition-opacity motion-reduce:transition-none pointer-coarse:opacity-100",
        REVEAL[scope],
        "data-[shown=true]:opacity-100",
      )}
    >
      <div role="group" aria-label={`Rate this ${subject}`} className="flex gap-1">
        {CHOICES.map(({ value, label, Icon }) => (
          <Button
            key={value}
            type="button"
            size="sm"
            variant="ghost"
            aria-pressed={rating.value === value}
            disabled={rating.phase === "saving" || demo}
            title={demo ? DEMO_WRITE_TOOLTIP : undefined}
            onClick={() => void rating.choose(value)}
            className={cn("h-8 gap-1 px-2 text-xs pointer-coarse:h-11", rating.value === value && "bg-muted")}
          >
            <Icon aria-hidden className="size-3.5" />
            {label}
          </Button>
        ))}
      </div>
      <span role="status" className="text-xs text-muted-foreground">
        {rating.phase === "saved" ? "Thanks, noted" : ""}
      </span>
      {rating.error !== null && (
        <span role="alert" className="text-xs text-destructive">
          {rating.error}
        </span>
      )}
    </div>
  );
}
