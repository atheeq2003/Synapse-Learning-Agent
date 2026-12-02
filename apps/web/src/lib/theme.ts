// Light / Dark / System, kept in local storage (the per-account save comes later).
export type Theme = "light" | "dark" | "system";

export const THEME_KEY = "synapse-theme";
export const THEMES: readonly Theme[] = ["light", "dark", "system"];

export function isTheme(value: unknown): value is Theme {
  return value === "light" || value === "dark" || value === "system";
}

type Store = Pick<Storage, "getItem" | "setItem">;

function browserStore(): Store | undefined {
  try {
    return window.localStorage;
  } catch {
    return undefined; // storage blocked
  }
}

/** The saved theme; System when nothing is saved or storage is unavailable. */
export function readTheme(store: Store | undefined = browserStore()): Theme {
  try {
    const value = store?.getItem(THEME_KEY);
    return isTheme(value) ? value : "system";
  } catch {
    return "system";
  }
}

const THEME_EVENT = "synapse-theme-change";
let chosen: Theme | null = null; // survives blocked storage for the rest of the visit

export function saveTheme(theme: Theme, store: Store | undefined = browserStore()): void {
  chosen = theme;
  try {
    store?.setItem(THEME_KEY, theme);
  } catch {
    // The theme still applies for this visit.
  }
  if (typeof window !== "undefined") window.dispatchEvent(new Event(THEME_EVENT));
}

/** For `useSyncExternalStore`: the theme now, and a way to hear that it changed. */
export function currentTheme(): Theme {
  return chosen ?? readTheme();
}

export function subscribeTheme(listener: () => void): () => void {
  window.addEventListener(THEME_EVENT, listener);
  window.addEventListener("storage", listener);
  return () => {
    window.removeEventListener(THEME_EVENT, listener);
    window.removeEventListener("storage", listener);
  };
}

export function prefersDark(): boolean {
  return typeof window.matchMedia === "function" && window.matchMedia("(prefers-color-scheme: dark)").matches;
}

export function resolveTheme(theme: Theme, systemIsDark: boolean): "light" | "dark" {
  return theme === "system" ? (systemIsDark ? "dark" : "light") : theme;
}

/** Put the theme on the page at once. */
export function applyTheme(theme: Theme, root: HTMLElement = document.documentElement): void {
  const resolved = resolveTheme(theme, prefersDark());
  root.classList.toggle("dark", resolved === "dark");
  root.style.colorScheme = resolved;
}

/**
 * Runs before the first paint so a saved theme does not flash. Mirrors `readTheme` + `applyTheme`.
 * A fixed string with nothing spliced in; a test checks that its key is `THEME_KEY`.
 */
export const THEME_SCRIPT = `(function(){try{var t=null;try{t=localStorage.getItem("synapse-theme")}catch(e){}if(t!=="light"&&t!=="dark")t="system";var d=t==="dark"||(t==="system"&&window.matchMedia&&window.matchMedia("(prefers-color-scheme: dark)").matches);var r=document.documentElement;r.classList.toggle("dark",d);r.style.colorScheme=d?"dark":"light"}catch(e){}})();`;
