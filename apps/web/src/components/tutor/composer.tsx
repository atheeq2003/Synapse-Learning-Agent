"use client";

import { type KeyboardEvent, useState } from "react";

import { Button } from "@/components/ui/button";

/** The message box. Enter sends, Shift+Enter adds a line; nothing is sent while a reply streams. */
export function Composer({
  disabled,
  waiting,
  onSend,
}: {
  /** Off for good reasons only: offline, or no thread. */
  disabled: boolean;
  /** A reply is still streaming: the composer waits for `msg.done`. */
  waiting: boolean;
  onSend: (text: string) => void;
}) {
  const [text, setText] = useState("");
  const blocked = disabled || waiting;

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
        disabled={disabled}
        onChange={(event) => setText(event.target.value)}
        onKeyDown={onKeyDown}
        placeholder="Ask the tutor"
        maxLength={4000}
        className="min-h-14 flex-1 resize-none rounded-md border border-input bg-background px-3 py-2 text-sm focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary disabled:opacity-60"
      />
      <Button type="submit" disabled={blocked || text.trim() === ""}>
        Send
      </Button>
    </form>
  );
}
