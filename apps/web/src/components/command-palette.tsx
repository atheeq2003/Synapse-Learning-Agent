"use client";

import { type KeyboardEvent, useEffect, useId, useMemo, useState } from "react";

import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { api } from "@/lib/api";
import {
  ACTION_ITEMS,
  type PaletteItem,
  contentItems,
  filterItems,
} from "@/lib/command-palette";

type Props = {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onRun: (item: PaletteItem) => void;
};

/** `⌘K` / `Ctrl+K`: jump to a topic or concept, start reviews, or start a new topic. */
export function CommandPalette({ open, onOpenChange, onRun }: Props) {
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="top-[20%] translate-y-0 gap-0 space-y-2 p-3">
        <DialogTitle className="sr-only">Command palette</DialogTitle>
        <DialogDescription className="sr-only">
          Type to find a topic, a concept or an action. Use the arrow keys and Enter.
        </DialogDescription>
        <PaletteBody onRun={onRun} />
      </DialogContent>
    </Dialog>
  );
}

/** Mounted only while the palette is open, so each opening starts with an empty query. */
function PaletteBody({ onRun }: { onRun: (item: PaletteItem) => void }) {
  const listId = useId();
  const [query, setQuery] = useState("");
  const [active, setActive] = useState(0);
  // Topics and concepts arrive from the API; until then only the actions are listed.
  const [content, setContent] = useState<PaletteItem[]>([]);
  const [failed, setFailed] = useState(false);
  // The ask action is listed only where the ask box is shown (not for demo accounts or agents off).
  const [askAvailable, setAskAvailable] = useState(false);

  useEffect(() => {
    let live = true;
    void api()
      .agentAllowance()
      .then((allowance) => {
        if (live && allowance.ok) setAskAvailable(allowance.data.available);
      });
    void Promise.all([api().topics(), api().dashboard()]).then(([topics, dashboard]) => {
      if (!live) return;
      if (!topics.ok && !dashboard.ok) {
        setFailed(true);
        return;
      }
      setContent(
        contentItems(
          topics.ok ? topics.data.items : [],
          dashboard.ok ? dashboard.data.graph : [],
        ),
      );
      setFailed(!topics.ok || !dashboard.ok);
    });
    return () => {
      live = false;
    };
  }, []);

  const items = useMemo(
    () =>
      filterItems(
        [...ACTION_ITEMS.filter((item) => askAvailable || item.id !== "action:ask"), ...content],
        query,
      ),
    [askAvailable, content, query],
  );
  const index = items.length === 0 ? 0 : Math.min(active, items.length - 1);

  function onKeyDown(event: KeyboardEvent<HTMLInputElement>) {
    if (items.length === 0) return;
    if (event.key === "ArrowDown") {
      event.preventDefault();
      setActive((index + 1) % items.length);
    } else if (event.key === "ArrowUp") {
      event.preventDefault();
      setActive((index - 1 + items.length) % items.length);
    } else if (event.key === "Enter") {
      event.preventDefault();
      const chosen = items[index];
      if (chosen) onRun(chosen);
    }
  }

  return (
    <>
      <Input
        autoFocus
        role="combobox"
        aria-label="Search topics, concepts and actions"
        aria-expanded="true"
        aria-controls={listId}
        aria-autocomplete="list"
        aria-activedescendant={items.length > 0 ? `${listId}-${index}` : undefined}
        placeholder="Jump to a topic, concept or action"
        value={query}
        onChange={(event) => {
          setQuery(event.target.value);
          setActive(0);
        }}
        onKeyDown={onKeyDown}
      />
      {failed ? (
        <p role="status" className="px-2 text-sm text-muted-foreground">
          Topics and concepts can&apos;t be loaded right now. Actions still work.
        </p>
      ) : null}
      <ul id={listId} role="listbox" aria-label="Results" className="max-h-80 overflow-y-auto">
        {items.map((item, i) => (
          <li
            key={item.id}
            id={`${listId}-${i}`}
            role="option"
            aria-selected={i === index}
            onMouseDown={(event) => event.preventDefault()}
            onClick={() => onRun(item)}
            onMouseEnter={() => setActive(i)}
            className={
              "flex cursor-pointer items-center justify-between gap-3 rounded-md px-3 py-2 text-sm " +
              (i === index ? "bg-muted text-foreground" : "text-muted-foreground")
            }
          >
            <span className="truncate">{item.label}</span>
            <span className="shrink-0 text-xs">{item.group}</span>
          </li>
        ))}
      </ul>
      {items.length === 0 ? (
        <p role="status" className="px-3 py-2 text-sm text-muted-foreground">
          No matches.
        </p>
      ) : null}
    </>
  );
}
