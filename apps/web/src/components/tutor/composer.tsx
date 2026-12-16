"use client";

import { type KeyboardEvent, useState } from "react";

import { useIsDemo } from "@/components/demo-context";
import { Button } from "@/components/ui/button";
import { DEMO_WRITE_TOOLTIP } from "@/lib/demo";

/** The message box. Enter sends, Shift+Enter adds a line; nothing is sent while a reply streams. */
export function Composer({
  disabled,
  waiting,
  onSend,
  draft = null,
}: {
  /** Off for good reasons only: offline, or no thread. */
  disabled: boolean;
  /** A reply is still streaming: the composer waits for `msg.done`. */
  waiting: boolean;
  onSend: (text: string) => void;
  /** Text to put in the box, unsent, each time `seq` changes. */
  draft?: { text: string; seq: number } | null;
}) {
  const [text, setText] = useState("");
  const demo = useIsDemo();
  const blocked = disabled || waiting || demo;

  // A new draft replaces the text once (adjusting state while rendering, not in an effect).
  const [applied, setApplied] = useState<number | null>(null);
  if (draft !== null && draft.seq !== applied) {
    setApplied(draft.seq);
    setText(draft.text);
  }

  function submit() {
    const content = text.trim();
    if (blocked || content === "") return;
    setText("");
    onSend(content);
  }

  function onKeyDown(event: KeyboardEvent<HTMLTextAreaElement>) {
    if (event.key !== "Enter" || event.shiftKey || event.nativeEvent.isComposing) return;
    event.preventDefault();
    submit();
  }

  return (
    <form
      className="flex items-end gap-2 border-t border-border p-3"
      onSubmit={(event) => {
        event.preventDefault();
        submit();
      }}
    >
      <label className="sr-only" htmlFor="tutor-composer">
        Message the tutor
      </label>
      <textarea
        id="tutor-composer"
        rows={2}
        value={text}
        disabled={disabled || demo}
        title={demo ? DEMO_WRITE_TOOLTIP : undefined}
        onChange={(event) => setText(event.target.value)}
        onKeyDown={onKeyDown}
        placeholder={demo ? DEMO_WRITE_TOOLTIP : "Ask the tutor"}
        maxLength={4000}
        className="min-h-14 flex-1 resize-none rounded-md border border-input bg-background px-3 py-2 text-sm focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary disabled:opacity-60"
      />
      <Button
        type="submit"
        disabled={blocked || text.trim() === ""}
        title={demo ? DEMO_WRITE_TOOLTIP : undefined}
      >
        Send
      </Button>
    </form>
  );
}
