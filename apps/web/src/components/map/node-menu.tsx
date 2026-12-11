"use client";

import { useRef } from "react";

import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { type NodeAction, type NodeActionKind } from "@/lib/map/actions";

/**
 * The action menu of one node, opened by right-click, `Shift+F10`, the menu key or a long press.
 * It is anchored at (x, y) inside the canvas. Picking an action hands it to the page; closing
 * without a pick gives focus back to the node.
 */
export function NodeMenu({
  x,
  y,
  items,
  disabled,
  onPick,
  onClose,
  onRestoreFocus,
}: {
  x: number;
  y: number;
  items: readonly NodeAction[];
  /** Actions are off until the map is stored. */
  disabled: boolean;
  onPick: (kind: NodeActionKind) => void;
  onClose: () => void;
  onRestoreFocus: () => void;
}) {
  // A pick that opens its own surface may take focus (the tutor, the summary, the explainer): the
  // node gets focus back only after the others. Know and don't know open nothing that takes it.
  const picked = useRef(false);
  return (
    <DropdownMenu open onOpenChange={(open) => !open && onClose()}>
      <DropdownMenuTrigger asChild>
        <span aria-hidden className="pointer-events-none absolute size-px" style={{ left: x, top: y }} />
      </DropdownMenuTrigger>
      <DropdownMenuContent
        align="start"
        aria-label="Concept actions"
        onCloseAutoFocus={(event) => {
          event.preventDefault();
          if (!picked.current) onRestoreFocus();
        }}
      >
        {items.map((item) => (
          <DropdownMenuItem
            key={item.kind}
            disabled={disabled}
            onSelect={() => {
              picked.current = item.kind !== "know" && item.kind !== "dontKnow";
              onPick(item.kind);
            }}
          >
            {item.label}
          </DropdownMenuItem>
        ))}
      </DropdownMenuContent>
    </DropdownMenu>
  );
}
