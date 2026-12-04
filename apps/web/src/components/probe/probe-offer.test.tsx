import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, test, vi } from "vitest";

import { ProbeOfferCard } from "./probe-offer";

function setup(status: "preparing" | "ready" | "active" | "taken", extra: { starting?: boolean; error?: string } = {}) {
  const onStart = vi.fn();
  const onDismiss = vi.fn();
  render(
    <ProbeOfferCard
      status={status}
      starting={extra.starting ?? false}
      error={extra.error ?? null}
      onStart={onStart}
      onDismiss={onDismiss}
    />,
  );
  return { onStart, onDismiss };
}

describe("ProbeOfferCard", () => {
  test("says it is preparing and offers no Start until 3 concepts have questions", () => {
    setup("preparing");
    expect(screen.getByText("Preparing your 60-second check…")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Start" })).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Not now" })).toBeInTheDocument();
  });

  test("asks the question with Start and Not now once ready", async () => {
    const user = userEvent.setup();
    const { onStart, onDismiss } = setup("ready");
    expect(screen.getByText("Take a 60-second check to skip what you already know?")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Start" }));
    expect(onStart).toHaveBeenCalledTimes(1);
    await user.click(screen.getByRole("button", { name: "Not now" }));
    expect(onDismiss).toHaveBeenCalledTimes(1);
  });

  test("shows a failed start and disables Start while starting", () => {
    setup("ready", { starting: true, error: "The check is not ready yet. Try again in a moment." });
    expect(screen.getByRole("alert")).toHaveTextContent("not ready yet");
    expect(screen.getByRole("button", { name: "Starting…" })).toBeDisabled();
  });

  test("shows nothing while a probe is open or after one was taken", () => {
    const { unmount } = render(
      <ProbeOfferCard status="active" starting={false} error={null} onStart={vi.fn()} onDismiss={vi.fn()} />,
    );
    expect(screen.queryByTestId("probe-offer")).not.toBeInTheDocument();
    unmount();
    render(<ProbeOfferCard status="taken" starting={false} error={null} onStart={vi.fn()} onDismiss={vi.fn()} />);
    expect(screen.queryByTestId("probe-offer")).not.toBeInTheDocument();
  });
});
