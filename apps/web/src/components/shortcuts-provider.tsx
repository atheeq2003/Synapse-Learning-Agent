"use client";

import { useRouter } from "next/navigation";
import { type ReactNode, useEffect, useState } from "react";

import { CommandPalette } from "@/components/command-palette";
import { useNewTopic } from "@/components/new-topic-provider";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogTitle,
} from "@/components/ui/dialog";
import type { PaletteItem } from "@/lib/command-palette";
import {
  type ChordState,
  SHORTCUT_LIST,
  anyDialogOpen,
  isPaletteKey,
  routeFor,
  shortcutFor,
} from "@/lib/shortcuts";

/**
 * Owns the global keys of the signed-in app: `⌘K` / `Ctrl+K` opens the command palette, `G D`,
 * `G R` and `G M` go to Dashboard, Review and Memory, and `?` lists the shortcuts. `N` is owned by
 * the New topic provider above this one. Keys do nothing while a dialog is open.
 */
export function ShortcutsProvider({ children }: { children: ReactNode }) {
  const router = useRouter();
  const { openNewTopic } = useNewTopic();
  const [paletteOpen, setPaletteOpen] = useState(false);
  const [helpOpen, setHelpOpen] = useState(false);
  const modalOpen = paletteOpen || helpOpen;

  useEffect(() => {
    let chord: ChordState = null;
    function onKey(event: KeyboardEvent) {
      // A dialog this provider does not own (New topic, for one) also holds the keys.
      const blocked = modalOpen || anyDialogOpen();
      if (isPaletteKey(event)) {
        event.preventDefault();
        if (!blocked) setPaletteOpen(true);
        return;
      }
      if (blocked) return;
      const result = shortcutFor(event, chord, Date.now());
      chord = result.chord;
      if (result.action === null) return;
      event.preventDefault();
      if (result.action === "show-shortcuts") {
        setHelpOpen(true);
        return;
      }
      const href = routeFor(result.action);
      if (href !== null) router.push(href);
    }
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [modalOpen, router]);

  function run(item: PaletteItem) {
    setPaletteOpen(false);
    const { target } = item;
    if (target.kind === "new-topic") openNewTopic();
    else if (target.kind === "shortcuts") setHelpOpen(true);
    else router.push(target.href);
  }

  return (
    <>
      {children}
      <CommandPalette open={paletteOpen} onOpenChange={setPaletteOpen} onRun={run} />
      <ShortcutsHelp open={helpOpen} onOpenChange={setHelpOpen} />
    </>
  );
}

function ShortcutsHelp({
  open,
  onOpenChange,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
}) {
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent>
        <DialogTitle className="font-display text-xl">Keyboard shortcuts</DialogTitle>
        <DialogDescription className="sr-only">
          The keys that work anywhere in Synapse, except while you are typing in a field.
        </DialogDescription>
        <ul className="space-y-2">
          {SHORTCUT_LIST.map((shortcut) => (
            <li key={shortcut.label} className="flex items-center justify-between gap-4 text-sm">
              <span>{shortcut.label}</span>
              <span className="flex shrink-0 gap-1">
                {shortcut.keys.map((key) => (
                  <kbd
                    key={key}
                    className="rounded border border-border bg-muted px-1.5 py-0.5 font-mono text-xs"
                  >
                    {key}
                  </kbd>
                ))}
              </span>
            </li>
          ))}
        </ul>
      </DialogContent>
    </Dialog>
  );
}
