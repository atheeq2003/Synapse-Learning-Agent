"use client";

import { Trash2 } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";

import { ConceptPanel } from "@/components/check/concept-panel";
import { useIsDemo } from "@/components/demo-context";
import { Button } from "@/components/ui/button";
import { DEMO_WRITE_TOOLTIP } from "@/lib/demo";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogTitle,
} from "@/components/ui/dialog";
import { api, type MemoryItem, type MemoryNote } from "@/lib/api";
import { failureText } from "@/lib/messages";

const HEADING = "heading";

export const KIND_LABELS: Record<MemoryNote["kind"], string> = {
  learned_where: "Where you learned it",
  analogy_worked: "An analogy that worked",
  misconception: "A misconception",
};

const dateFormat = new Intl.DateTimeFormat("en", { dateStyle: "medium" });

/**
 * An expanded memory row: the concept's notes, each with a delete control, "Delete all notes",
 * and the same "I know this" / "I don't know this" actions as the map. It shows what the API
 * sends and asks the list to reload when a state may have changed.
 */
export function MemoryNotes({
  concept,
  onDeleted,
  onStatus,
  onChanged,
  onClose,
  onOpenScore,
}: {
  concept: MemoryItem;
  /** A delete went through: how many notes are left, and the words to announce. */
  onDeleted: (remaining: number, message: string) => void;
  onStatus: (message: string) => void;
  /** The API may have changed the concept's state: load the list again. */
  onChanged: () => void;
  onClose: () => void;
  onOpenScore?: () => void;
}) {
  const demo = useIsDemo();
  const [notes, setNotes] = useState<MemoryNote[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [confirming, setConfirming] = useState(false);
  const deleteButtons = useRef(new Map<string, HTMLButtonElement>());
  const heading = useRef<HTMLHeadingElement>(null);
  const deleteAllButton = useRef<HTMLButtonElement>(null);
  // Where focus goes after a delete: a note id, or the heading. Applied after the render that
  // re-enables the buttons; a disabled button cannot take focus.
  const focusAfterDelete = useRef<string | null>(null);

  useEffect(() => {
    const wanted = focusAfterDelete.current;
    if (wanted === null || busy !== null) return;
    focusAfterDelete.current = null;
    const target = wanted === HEADING ? null : deleteButtons.current.get(wanted);
    (target ?? heading.current)?.focus();
  }, [notes, busy]);
  const conceptId = concept.concept_id;

  useEffect(() => {
    let live = true;
    void api()
      .memoryNotes(conceptId)
      .then((result) => {
        if (!live) return;
        if (result.ok) setNotes(result.data.items);
        else setError(failureText(result));
      });
    return () => {
      live = false;
    };
  }, [conceptId]);

  async function remove(note: MemoryNote, index: number) {
    if (busy !== null || notes === null) return;
    setBusy(note.id);
    setError(null);
    const result = await api().deleteMemoryNote(note.id);
    setBusy(null);
    if (!result.ok) {
      setError(failureText(result));
      return;
    }
    const left = notes.filter((n) => n.id !== note.id);
    setNotes(left);
    // The list shows at most 50 notes; the row's count is the server's total.
    onDeleted(Math.max(concept.notes - 1, left.length), "Note deleted. The tutor won't use it again.");
    // Keep focus in the list: on the next note's delete control, else the heading.
    const next = left[Math.min(index, left.length - 1)];
    focusAfterDelete.current = next ? next.id : HEADING;
  }

  async function removeAll() {
    if (busy !== null) return;
    setBusy("all");
    setError(null);
    const result = await api().deleteMemoryNotes(conceptId);
    setBusy(null);
    setConfirming(false);
    if (!result.ok) {
      setError(failureText(result));
      return;
    }
    setNotes([]);
    const count = result.data.deleted;
    onDeleted(0, count === 1 ? "1 note deleted." : `${count} notes deleted.`);
  }

  const noChip = useCallback(() => undefined, []);
  const changed = useCallback(() => {
    onStatus(`${concept.name} updated.`);
    onChanged();
  }, [concept.name, onChanged, onStatus]);

  return (
    <div className="space-y-4 rounded-md bg-muted/40 p-3">
      <div className="space-y-2">
        <h2
          ref={heading}
          tabIndex={-1}
          className="text-sm font-medium focus-visible:outline-2 focus-visible:outline-ring"
        >
          Notes on {concept.name}
        </h2>
        {error !== null && (
          <p role="alert" className="text-destructive">
            {error}
          </p>
        )}
        {notes === null && error === null ? (
          <p aria-busy="true" className="text-muted-foreground">
            Loading notes…
          </p>
        ) : notes !== null && notes.length === 0 ? (
          <p className="text-muted-foreground">No notes on this concept.</p>
        ) : notes !== null ? (
          <ul className="space-y-2" data-testid="memory-notes">
            {notes.map((note, index) => (
              <li key={note.id} className="flex items-start justify-between gap-2">
                <div className="min-w-0">
                  <p className="text-xs text-muted-foreground">
                    {KIND_LABELS[note.kind]} ·{" "}
                    <time dateTime={note.created_at}>
                      {dateFormat.format(new Date(note.created_at))}
                    </time>
                  </p>
                  <p className="break-words">{note.text}</p>
                </div>
                <Button
                  ref={(node) => {
                    if (node) deleteButtons.current.set(note.id, node);
                    else deleteButtons.current.delete(note.id);
                  }}
                  type="button"
                  variant="ghost"
                  size="icon"
                  aria-label={`Delete note: ${KIND_LABELS[note.kind]}, ${note.text}`}
                  title={demo ? DEMO_WRITE_TOOLTIP : "Delete note"}
                  disabled={busy !== null || demo}
                  onClick={() => void remove(note, index)}
                >
                  <Trash2 aria-hidden />
                </Button>
              </li>
            ))}
          </ul>
        ) : null}
        {notes !== null && notes.length > 1 && (
          <Button
            ref={deleteAllButton}
            type="button"
            variant="outline"
            size="sm"
            disabled={busy !== null || demo}
            title={demo ? DEMO_WRITE_TOOLTIP : undefined}
            onClick={() => setConfirming(true)}
          >
            Delete all notes
          </Button>
        )}
      </div>
      <ConceptPanel
        concept={{
          ref: conceptId,
          name: concept.name,
          conceptId,
          state: concept.state,
          misconception: concept.misconception,
          score: concept.score,
        }}
        onOpenScore={onOpenScore}
        onChip={noChip}
        onChanged={changed}
        onClose={onClose}
      />
      <Dialog open={confirming} onOpenChange={setConfirming}>
        <DialogContent
          onCloseAutoFocus={(event) => {
            event.preventDefault();
            (deleteAllButton.current ?? heading.current)?.focus();
          }}
        >
          <DialogTitle>Delete all notes on {concept.name}?</DialogTitle>
          <DialogDescription>
            The tutor won&apos;t use these {Math.max(concept.notes, notes?.length ?? 0)} notes again. Your state on this
            concept stays as it is.
          </DialogDescription>
          <div className="mt-4 flex justify-end gap-2">
            <Button type="button" variant="outline" onClick={() => setConfirming(false)}>
              Cancel
            </Button>
            <Button
              type="button"
              variant="destructive"
              disabled={busy !== null}
              onClick={() => void removeAll()}
            >
              Delete notes
            </Button>
          </div>
        </DialogContent>
      </Dialog>
    </div>
  );
}
