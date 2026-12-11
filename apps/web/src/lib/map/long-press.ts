// A touch held on a node opens its action menu. Pure timer logic: the DOM events feed it.

/** How long a touch must stay put before it counts as a long press (ms). */
export const LONG_PRESS_MS = 500;
/** How far a touch may drift before it is a pan, not a press (px). */
export const LONG_PRESS_SLOP_PX = 10;

export type Press = { ref: string; clientX: number; clientY: number };

export type LongPress = {
  /** Begins a press; `onFire` runs once if the touch holds for the delay. */
  start(press: Press, onFire: (press: Press) => void): void;
  move(clientX: number, clientY: number): void;
  /** The touch ended. True when the press had fired, so the click that follows must be dropped. */
  release(): boolean;
  cancel(): void;
};

export function createLongPress(delayMs = LONG_PRESS_MS): LongPress {
  let timer: ReturnType<typeof setTimeout> | undefined;
  let origin: Press | null = null;
  let fired = false;

  const clear = () => {
    if (timer !== undefined) clearTimeout(timer);
    timer = undefined;
    origin = null;
  };

  return {
    start(press, onFire) {
      clear();
      fired = false;
      origin = press;
      timer = setTimeout(() => {
        timer = undefined;
        const held = origin;
        if (held === null) return;
        fired = true;
        onFire(held);
      }, delayMs);
    },
    move(clientX, clientY) {
      const held = origin;
      if (held === null) return;
      if (Math.hypot(clientX - held.clientX, clientY - held.clientY) > LONG_PRESS_SLOP_PX) clear();
    },
    release() {
      const didFire = fired;
      clear();
      fired = false;
      return didFire;
    },
    cancel() {
      clear();
      fired = false;
    },
  };
}
