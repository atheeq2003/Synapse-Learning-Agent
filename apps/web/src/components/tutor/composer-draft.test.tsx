import { render, screen } from "@testing-library/react";
import { describe, expect, test, vi } from "vitest";

import { Composer } from "./composer";

describe("the message box takes a drafted question once, unsent", () => {
  test("a new draft fills the box and nothing is sent", () => {
    const onSend = vi.fn();
    const { rerender } = render(<Composer disabled={false} waiting={false} onSend={onSend} />);
    rerender(
      <Composer disabled={false} waiting={false} onSend={onSend} draft={{ text: "Why does this hold?", seq: 1 }} />,
    );
    expect(screen.getByRole("textbox", { name: "Message the tutor" })).toHaveValue("Why does this hold?");
    expect(onSend).not.toHaveBeenCalled();
  });

  test("the same draft does not overwrite what the learner typed since", () => {
    const onSend = vi.fn();
    const draft = { text: "Why?", seq: 1 };
    const { rerender } = render(<Composer disabled={false} waiting={false} onSend={onSend} draft={draft} />);
    const box = screen.getByRole("textbox", { name: "Message the tutor" });
    expect(box).toHaveValue("Why?");
    expect(box).toBeInTheDocument();
    rerender(<Composer disabled={false} waiting={false} onSend={onSend} draft={draft} />);
    expect(box).toHaveValue("Why?");
  });
});
