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

/** A random key; `randomUUID` exists only in secure contexts, so fall back to random bytes. */
export function newKey(): string {
  if (typeof crypto.randomUUID === "function") return crypto.randomUUID();
  const bytes = crypto.getRandomValues(new Uint8Array(16));
  return Array.from(bytes, (b) => b.toString(16).padStart(2, "0")).join("");
}

/**
 * One rating target: a whole tutor message (`blockId` null) or one analogy block in it. Choosing
 * the other value sends a new request (a new key), and the newest rating is the one that counts.
 */
export function useRating(messageId: string, blockId: string | null) {
  const [state, setState] = useState<RatingState>({ value: null, phase: "idle", error: null });
  const saving = useRef(false);
  // The key of a request that failed: a retry of the same choice reuses it, so a request that did
  // commit (only its answer was lost) is not written twice.
  const pending = useRef<{ value: RatingValue; key: string } | null>(null);

  const choose = useCallback(
    async (value: RatingValue) => {
      if (saving.current || state.value === value) return;
      saving.current = true;
      setState((s) => ({ ...s, phase: "saving", error: null }));
      const key = pending.current?.value === value ? pending.current.key : newKey();
      pending.current = { value, key };
      let result;
      try {
        result = await api().rateMessage(messageId, { rating: value, blockId, idempotencyKey: key });
      } finally {
        saving.current = false;
      }
      if (result.ok) pending.current = null;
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
