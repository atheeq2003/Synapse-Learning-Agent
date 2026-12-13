import { render, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, describe, expect, test, vi } from "vitest";

const fake = vi.hoisted(() => ({
  usage: vi.fn(),
  instance: vi.fn(),
}));
vi.mock("@/lib/api", async (original) => ({
  ...(await original<typeof import("@/lib/api")>()),
  api: () => fake,
}));

import { ReducedModeNote } from "@/components/tutor/reduced-mode-note";

const instanceWith = (budgets: boolean) => ({
  ok: true,
  data: { flags: { budgets } },
});
const usageReduced = { ok: true, data: { reduced: true, resets_on: "2027-01-01" } };
const usageNormal = { ok: true, data: { reduced: false, resets_on: "2027-01-01" } };

describe("ReducedModeNote", () => {
  beforeEach(() => {
    fake.usage.mockReset();
    fake.instance.mockReset();
  });

  test("shows the reset day while the learner is in reduced mode", async () => {
    fake.instance.mockResolvedValue(instanceWith(true));
    fake.usage.mockResolvedValue(usageReduced);
    render(<ReducedModeNote />);
    const note = await screen.findByTestId("reduced-mode");
    expect(within(note).getByText("Reduced mode")).toBeInTheDocument();
    expect(within(note).getByText("Shorter answers on a smaller model until 1 Jan.")).toBeInTheDocument();
  });

  test("stays hidden when the learner is not in reduced mode", async () => {
    fake.instance.mockResolvedValue(instanceWith(true));
    fake.usage.mockResolvedValue(usageNormal);
    render(<ReducedModeNote />);
    await waitFor(() => expect(fake.usage).toHaveBeenCalled());
    expect(screen.queryByTestId("reduced-mode")).toBeNull();
  });

  test("reads usage again when the refresh key changes, so a reply that passes the cap shows", async () => {
    fake.instance.mockResolvedValue(instanceWith(true));
    fake.usage.mockResolvedValueOnce(usageNormal).mockResolvedValueOnce(usageReduced);
    const view = render(<ReducedModeNote refreshKey={0} />);
    await waitFor(() => expect(fake.usage).toHaveBeenCalledTimes(1));
    expect(screen.queryByTestId("reduced-mode")).toBeNull();
    view.rerender(<ReducedModeNote refreshKey={1} />);
    expect(await screen.findByTestId("reduced-mode")).toBeInTheDocument();
    expect(fake.usage).toHaveBeenCalledTimes(2);
  });

  test("never reads usage when budgets are off on this instance", async () => {
    fake.instance.mockResolvedValue(instanceWith(false));
    fake.usage.mockResolvedValue(usageReduced);
    render(<ReducedModeNote />);
    await waitFor(() => expect(fake.instance).toHaveBeenCalled());
    expect(fake.usage).not.toHaveBeenCalled();
    expect(screen.queryByTestId("reduced-mode")).toBeNull();
  });

  test("shows no badge when the usage read fails", async () => {
    fake.instance.mockResolvedValue(instanceWith(true));
    fake.usage.mockResolvedValue({ ok: false, code: "unavailable", retryAfter: null, status: 503 });
    render(<ReducedModeNote />);
    await waitFor(() => expect(fake.usage).toHaveBeenCalled());
    expect(screen.queryByTestId("reduced-mode")).toBeNull();
  });

  test("ignores a usage answer that arrives after unmount", async () => {
    fake.instance.mockResolvedValue(instanceWith(true));
    let answer!: (value: typeof usageReduced) => void;
    fake.usage.mockReturnValue(new Promise((resolve) => (answer = resolve)));
    const view = render(<ReducedModeNote />);
    await waitFor(() => expect(fake.usage).toHaveBeenCalled());
    view.unmount();
    answer(usageReduced);
    await Promise.resolve();
    expect(screen.queryByTestId("reduced-mode")).toBeNull();
  });
});
