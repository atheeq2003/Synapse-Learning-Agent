// The event source a map stream reads from. Pulled out of the stream hook so that a second map
// reader (More depth) can use the same browser source without importing the hook's module.

/** The part of `EventSource` the map readers use, so a test can stand in for it. */
export type StreamSource = {
  readyState: number;
  onopen: ((event: Event) => void) | null;
  onerror: ((event: Event) => void) | null;
  addEventListener(type: string, listener: (event: MessageEvent<string>) => void): void;
  close(): void;
};

export type SourceFactory = (url: string) => StreamSource;

/** `EventSource`'s readyState once the browser has given up on the stream. */
export const CLOSED = 2;

export const browserSource: SourceFactory = (url) =>
  new EventSource(url, { withCredentials: true }) as unknown as StreamSource;
