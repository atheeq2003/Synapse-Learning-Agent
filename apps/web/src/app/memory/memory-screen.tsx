"use client";

import {
  ChevronDown,
  ChevronRight,
} from "lucide-react";
import {
  type FormEvent,
  Fragment,
  useCallback,
  useEffect,
  useRef,
  useState,
} from "react";

import { ExportPanel } from "@/components/memory/export-panel";
import { MemoryNotes } from "@/components/memory/memory-notes";
import { ResetPanel } from "@/components/memory/reset-panel";
import { ScoreExplainer } from "@/components/score/score-explainer";
import { SignedInPage } from "@/components/signed-in-page";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { api, type MemoryItem } from "@/lib/api";
import { failureText } from "@/lib/messages";
import { StateChip } from "@/components/states/state-chip";

export const EMPTY_TEXT =
  "Nothing here yet. Your memory fills in as you learn.";
export const PAGE_SIZE = 20;

const dateFormat = new Intl.DateTimeFormat("en", { dateStyle: "medium" });

/** `/memory`: what Synapse has noted about how you learn. It only renders what the API sends. */
export function MemoryScreen() {
  return (
    <SignedInPage>
      <MemoryList />
    </SignedInPage>
  );
}

/** The state chip of a memory row: the state the API computed, and the misconception pill. */
export function MemoryStateChip({ item, onOpenScore }: { item: MemoryItem; onOpenScore?: () => void }) {
  return (
    <StateChip
      state={item.state}
      misconception={item.misconception}
      score={item.score}
      onOpenScore={onOpenScore}
    />
  );
}

function topicsText(item: MemoryItem): string {
  return item.topics.length
    ? item.topics.map((t) => t.name).join(", ")
    : "No topic";
}

type Page = { items: MemoryItem[]; nextCursor: string | null };

export function MemoryList() {
  const [typed, setTyped] = useState("");
  const [query, setQuery] = useState("");
  // The cursors of the pages before this one (the first page has none).
  const [cursors, setCursors] = useState<(string | undefined)[]>([undefined]);
  const [page, setPage] = useState<Page | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [status, setStatus] = useState("");
  const [attempt, setAttempt] = useState(0);
  const [open, setOpen] = useState<string | null>(null);
  const toggles = useRef(new Map<string, HTMLButtonElement>());
  // The row whose score is being explained, and what to give focus back to.
  const [explaining, setExplaining] = useState<MemoryItem | null>(null);
  const opener = useRef<HTMLElement | null>(null);
  const explain = useCallback((item: MemoryItem) => {
    opener.current = document.activeElement as HTMLElement | null;
    setExplaining(item);
  }, []);
  const closeExplainer = useCallback(() => setExplaining(null), []);
  const cursor = cursors[cursors.length - 1];

  useEffect(() => {
    let live = true;
    void api()
      .memory({ q: query || undefined, cursor, limit: PAGE_SIZE })
      .then((result) => {
        if (!live) return;
        if (result.ok) {
          setError(null);
          setPage({
            items: result.data.items,
            nextCursor: result.data.next_cursor,
          });
        } else {
          setError(failureText(result));
        }
      });
    return () => {
      live = false;
    };
  }, [query, cursor, attempt]);

  const reload = useCallback(() => setAttempt((n) => n + 1), []);
  // A state change is new activity, so the server now lists the row first: go back to the first
  // page, where the open row still is.
  const stateChanged = useCallback(() => {
    setCursors((list) => (list.length > 1 ? [undefined] : list));
    setAttempt((n) => n + 1);
  }, []);

  // After a reset every row is gone: start again from the first page, nothing expanded.
  const memoryReset = useCallback(() => {
    setOpen(null);
    setCursors([undefined]);
    setAttempt((n) => n + 1);
  }, []);

  function search(event: FormEvent) {
    event.preventDefault();
    const next = typed.trim();
    setOpen(null);
    setCursors([undefined]);
    setQuery(next);
    setAttempt((n) => n + 1);
    setStatus(next ? `Searching for ${next}.` : "Showing all concepts.");
  }

  function move(direction: "next" | "previous") {
    setOpen(null);
    // A second click before the next page has loaded would add the same cursor again.
    if (
      direction === "next" &&
      page?.nextCursor &&
      page.nextCursor !== cursor
    ) {
      setCursors((list) => [...list, page.nextCursor ?? undefined]);
      setStatus(`Page ${cursors.length + 1}.`);
    } else if (direction === "previous" && cursors.length > 1) {
      setCursors((list) => list.slice(0, -1));
      setStatus(`Page ${cursors.length - 1}.`);
    }
  }

  const collapse = useCallback((conceptId: string) => {
    setOpen(null);
    toggles.current.get(conceptId)?.focus();
  }, []);

  const noteDeleted = useCallback(
    (conceptId: string, remaining: number, message: string) => {
      setStatus(message);
      setPage(
        (current) =>
          current && {
            ...current,
            items: current.items.map((item) =>
              item.concept_id === conceptId
                ? { ...item, notes: remaining }
                : item,
            ),
          },
      );
    },
    [],
  );

  const items = page?.items ?? [];
  return (
    <section aria-labelledby="memory-title" className="max-w-3xl space-y-4">
      <h1 id="memory-title" className="font-display text-display">
        Memory
      </h1>
      <p className="text-muted-foreground">
        What Synapse has noted about how you learn. Delete a note that is wrong,
        or tell it what you know.
      </p>
      <ExportPanel />
      <ResetPanel onDone={memoryReset} />
      <form role="search" onSubmit={search} className="flex items-end gap-2">
        <div className="flex-1 space-y-1">
          <Label htmlFor="memory-search">Search concepts</Label>
          <Input
            id="memory-search"
            type="search"
            value={typed}
            maxLength={100}
            onChange={(event) => setTyped(event.target.value)}
          />
        </div>
        <Button type="submit" variant="outline">
          Search
        </Button>
      </form>
      <p
        role="status"
        aria-live="polite"
        data-testid="memory-status"
        className="sr-only"
      >
        {status}
      </p>
      {error ? (
        <p role="alert" className="text-destructive">
          {error}
        </p>
      ) : null}
      {error ? (
        <Button variant="outline" onClick={reload}>
          Try again
        </Button>
      ) : null}
      {page === null ? (
        error ? null : (
          <p aria-busy="true">Loading your memory…</p>
        )
      ) : items.length === 0 ? (
        <p className="text-muted-foreground" data-testid="memory-empty">
          {query ? `No concepts match “${query}”.` : EMPTY_TEXT}
        </p>
      ) : (
        <table className="w-full border-collapse text-left text-sm">
          <caption className="sr-only">
            Concepts in your memory, newest activity first
          </caption>
          <thead>
            <tr className="border-b border-border text-muted-foreground">
              <th scope="col" className="py-2 pr-2 font-medium">
                Concept
              </th>
              <th
                scope="col"
                className="hidden py-2 pr-2 font-medium sm:table-cell"
              >
                Topics
              </th>
              <th scope="col" className="py-2 pr-2 font-medium">
                State
              </th>
              <th scope="col" className="hidden py-2 font-medium sm:table-cell">
                Last activity
              </th>
            </tr>
          </thead>
          <tbody>
            {items.map((item) => {
              const expanded = open === item.concept_id;
              const panelId = `memory-row-${item.concept_id}`;
              const when = dateFormat.format(new Date(item.last_activity));
              return (
                <Fragment key={item.concept_id}>
                  <tr
                    className="border-b border-border align-top"
                    data-testid="memory-row"
                  >
                    <td className="py-2 pr-2">
                      <button
                        type="button"
                        ref={(node) => {
                          if (node) toggles.current.set(item.concept_id, node);
                          else toggles.current.delete(item.concept_id);
                        }}
                        aria-expanded={expanded}
                        aria-controls={panelId}
                        onClick={() =>
                          setOpen(expanded ? null : item.concept_id)
                        }
                        className="flex items-start gap-1 rounded-sm text-left font-medium hover:underline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring"
                      >
                        {expanded ? (
                          <ChevronDown
                            className="mt-0.5 size-4 shrink-0"
                            aria-hidden
                          />
                        ) : (
                          <ChevronRight
                            className="mt-0.5 size-4 shrink-0"
                            aria-hidden
                          />
                        )}
                        <span>
                          {item.name}
                          <span className="sr-only">
                            , {item.notes} {item.notes === 1 ? "note" : "notes"}
                          </span>
                        </span>
                      </button>
                      <span className="mt-1 block text-xs text-muted-foreground sm:hidden">
                        {topicsText(item)} · {when}
                      </span>
                    </td>
                    <td className="hidden py-2 pr-2 text-muted-foreground sm:table-cell">
                      {topicsText(item)}
                    </td>
                    <td className="py-2 pr-2">
                      <MemoryStateChip item={item} onOpenScore={() => explain(item)} />
                    </td>
                    <td className="hidden py-2 text-muted-foreground sm:table-cell">
                      <time dateTime={item.last_activity}>{when}</time>
                    </td>
                  </tr>
                  {expanded && (
                    <tr id={panelId}>
                      <td colSpan={4} className="pb-4 pt-2">
                        <MemoryNotes
                          concept={item}
                          onDeleted={(remaining, message) =>
                            noteDeleted(item.concept_id, remaining, message)
                          }
                          onStatus={setStatus}
                          onChanged={stateChanged}
                          onClose={() => collapse(item.concept_id)}
                          onOpenScore={() => explain(item)}
                        />
                      </td>
                    </tr>
                  )}
                </Fragment>
              );
            })}
          </tbody>
        </table>
      )}
      {page !== null && (cursors.length > 1 || page.nextCursor) ? (
        <nav
          aria-label="Memory pages"
          className="flex items-center justify-between gap-2"
        >
          <Button
            variant="outline"
            disabled={cursors.length <= 1}
            onClick={() => move("previous")}
          >
            Previous page
          </Button>
          <span className="text-sm text-muted-foreground">
            Page {cursors.length}
          </span>
          <Button
            variant="outline"
            disabled={!page.nextCursor}
            onClick={() => move("next")}
          >
            Next page
          </Button>
        </nav>
      ) : null}
      {/* A sheet at the side of the list, the whole screen on small ones. Focus stays inside. */}
      <Dialog open={explaining !== null} onOpenChange={(open) => !open && closeExplainer()}>
        <DialogContent
          data-testid="score-sheet"
          aria-describedby={undefined}
          className="left-0 top-0 h-dvh w-full max-w-none translate-x-0 translate-y-0 space-y-2 overflow-y-auto rounded-none border-0 p-4 md:left-auto md:right-0 md:w-tutor-panel-width md:border-l"
          // Radix returns focus only to a Dialog.Trigger; this sheet has none, so do it here.
          onCloseAutoFocus={(event) => {
            event.preventDefault();
            opener.current?.focus();
          }}
        >
          {explaining !== null && (
            <>
              <DialogTitle className="truncate text-sm text-muted-foreground">
                {explaining.name}
              </DialogTitle>
              <ScoreExplainer
                conceptId={explaining.concept_id}
                name={explaining.name}
                onClose={closeExplainer}
              />
            </>
          )}
        </DialogContent>
      </Dialog>
    </section>
  );
}
