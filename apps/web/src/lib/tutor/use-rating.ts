"use client";

import { useCallback, useRef, useState } from "react";

import { type RatingOut, api } from "@/lib/api";
import { failureText } from "@/lib/messages";

export type RatingValue = RatingOut["rating"];

export type RatingState = {
  /** What the learner last chose here (this visit only: the API has no read route for ratings). */
  value: RatingValue | null;
  phase: "idle" | "saving" | "saved" | "error";
  error: string | null;
};

/**
 * One rating target: a whole tutor message (`blockId` null) or one analogy block in it. Choosing
 * the other value sends a new request (a new key), and the newest rating is the one that counts.
 */
export function useRating(messageId: string, blockId: string | null) {
  const [state, setState] = useState<RatingState>({ value: null, phase: "idle", error: null });
  const saving = useRef(false);

  const choose = useCallback(
    async (value: RatingValue) => {
      if (saving.current || state.value === value) return;
      saving.current = true;
      setState((s) => ({ ...s, phase: "saving", error: null }));
      const result = await api().rateMessage(messageId, {
        rating: value,
        blockId,
        idempotencyKey: crypto.randomUUID(),
      });
      saving.current = false;
      setState((s) =>
        result.ok
          ? { value, phase: "saved", error: null }
          : { value: s.value, phase: "error", error: failureText(result) },
      );
    },
    [messageId, blockId, state.value],
  );

  return { ...state, choose };
}
