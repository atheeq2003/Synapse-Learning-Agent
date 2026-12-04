// "Reveal known" is remembered per topic, in this browser. It is a display choice only.
import { useCallback, useSyncExternalStore } from "react";

export const revealKey = (topicId: string) => `synapse:reveal-known:${topicId}`;

export function readReveal(topicId: string): boolean {
  try {
    return window.localStorage.getItem(revealKey(topicId)) === "1";
  } catch {
    return false;
  }
}

const listeners = new Set<() => void>();

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  window.addEventListener("storage", listener); // another tab changed it
  return () => {
    listeners.delete(listener);
    window.removeEventListener("storage", listener);
  };
}

export function useReveal(topicId: string): [boolean, (value: boolean) => void] {
  // The server render has no storage, so it says false; the browser reads the stored choice.
  const reveal = useSyncExternalStore(
    subscribe,
    () => readReveal(topicId),
    () => false,
  );
  const set = useCallback(
    (value: boolean) => {
      try {
        if (value) window.localStorage.setItem(revealKey(topicId), "1");
        else window.localStorage.removeItem(revealKey(topicId));
      } catch {
        // Storage can be blocked; the choice then does not last.
      }
      listeners.forEach((listener) => listener());
    },
    [topicId],
  );
  return [reveal, set];
}
