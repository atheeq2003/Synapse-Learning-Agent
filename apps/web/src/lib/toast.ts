// The toast queue: a tiny store the toast host reads and the shared API path writes to.
import type { Toast } from "@/lib/messages";

export const MAX_TOASTS = 3;

export type ToastItem = Toast & { id: number };

type Listener = () => void;

let items: readonly ToastItem[] = [];
let nextId = 1;
const listeners = new Set<Listener>();

function emit(): void {
  for (const listener of listeners) listener();
}

/** Show a toast. The newest MAX_TOASTS stay; an identical message already on screen is not repeated. */
export function pushToast(toast: Toast): void {
  if (items.some((item) => item.message === toast.message)) return;
  items = [...items, { ...toast, id: nextId++ }].slice(-MAX_TOASTS);
  emit();
}

export function dismissToast(id: number): void {
  const next = items.filter((item) => item.id !== id);
  if (next.length === items.length) return;
  items = next;
  emit();
}

export function clearToasts(): void {
  items = [];
  emit();
}

export function subscribeToasts(listener: Listener): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

export function getToasts(): readonly ToastItem[] {
  return items;
}
