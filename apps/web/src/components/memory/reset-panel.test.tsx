import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, test, vi } from "vitest";

import type { ResetStatus, Result } from "@/lib/api";

const fake = vi.hoisted(() => ({
  resetMemory: vi.fn(),
  resetStatus: vi.fn(),
}));
vi.mock("@/lib/api", async (original) => ({
  ...(await original<typeof import("@/lib/api")>()),
  api: () => fake,
}));

import {
  DONE_TEXT,
  FAILED_TEXT,
  ResetPanel,
  RUNNING_TEXT,
} from "./reset-panel";

const ID = "5c1d2e3f-0000-4000-8000-000000000077";
const status = (over: Partial<ResetStatus>): Result<ResetStatus> => ({
  ok: true,
  data: {
    id: ID,
    status: "queued",
    created_at: "2026-12-08T10:00:00Z",
    ...over,
  },
});
const LONG_WAIT = { timeout: 5000 };

beforeEach(() => {
  vi.resetAllMocks();
});

async function openDialog() {
  await userEvent.click(screen.getByRole("button", { name: "Delete memory" }));
  return screen.findByRole("dialog");
}

const confirmButton = () =>
  screen.getByRole("button", { name: "Delete my memory" });

describe("Delete memory", () => {
  test("the dialog says what is lost and that the account stays", async () => {
    render(<ResetPanel onDone={() => {}} />);
    const dialog = await openDialog();
    expect(dialog).toHaveTextContent("every concept state");
    expect(dialog).toHaveTextContent("misconception flags");
    expect(dialog).toHaveTextContent("memory notes");
    expect(dialog).toHaveTextContent("tutor threads");
    expect(dialog).toHaveTextContent("Your account and its login stay");
  });

  test("the button stays disabled until the word is typed exactly", async () => {
    render(<ResetPanel onDone={() => {}} />);
    await openDialog();
    const field = screen.getByLabelText(/to confirm/);
    expect(confirmButton()).toBeDisabled();
    for (const near of ["delet", "Delete", "DELETE", " delete", "delete ", "deletes"]) {
      await userEvent.clear(field);
      await userEvent.type(field, near);
      expect(confirmButton()).toBeDisabled();
    }
    await userEvent.clear(field);
    await userEvent.type(field, "delete");
    expect(confirmButton()).toBeEnabled();
    expect(fake.resetMemory).not.toHaveBeenCalled();
  });

  test("shows the running text, then the success message, and tells the page", async () => {
    const onDone = vi.fn();
    fake.resetMemory.mockResolvedValue(status({ status: "queued" }));
    fake.resetStatus.mockResolvedValue(
      status({ status: "done", ended_at: "2026-12-08T10:00:05Z" }),
    );
    render(<ResetPanel onDone={onDone} />);
    await openDialog();
    await userEvent.type(screen.getByLabelText(/to confirm/), "delete");
    await userEvent.click(confirmButton());

    expect(await screen.findByText(RUNNING_TEXT)).toBeInTheDocument();
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Delete memory" })).toBeDisabled();
    expect(await screen.findByText(DONE_TEXT, {}, LONG_WAIT)).toBeInTheDocument();
    expect(onDone).toHaveBeenCalledTimes(1);
    expect(fake.resetStatus).toHaveBeenCalledWith(ID);

    const [word, key] = fake.resetMemory.mock.calls[0] as [string, string];
    expect(word).toBe("delete");
    expect(key.length).toBeGreaterThanOrEqual(8);
  });

  test("a failed reset says so and offers to try again", async () => {
    fake.resetMemory.mockResolvedValue(status({ status: "queued" }));
    fake.resetStatus.mockResolvedValue(
      status({ status: "failed", ended_at: "2026-12-08T10:20:00Z" }),
    );
    const onDone = vi.fn();
    render(<ResetPanel onDone={onDone} />);
    await openDialog();
    await userEvent.type(screen.getByLabelText(/to confirm/), "delete");
    await userEvent.click(confirmButton());

    expect(await screen.findByRole("alert", {}, LONG_WAIT)).toHaveTextContent(
      FAILED_TEXT,
    );
    expect(screen.getByRole("button", { name: "Try again" })).toBeEnabled();
    expect(onDone).not.toHaveBeenCalled();
  });

  test("a refused request keeps the dialog open with the reason", async () => {
    fake.resetMemory.mockResolvedValue({
      ok: false,
      status: 422,
      code: "deletion_not_confirmed",
      retryAfter: null,
    });
    render(<ResetPanel onDone={() => {}} />);
    await openDialog();
    await userEvent.type(screen.getByLabelText(/to confirm/), "delete");
    await userEvent.click(confirmButton());
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Type delete to confirm.",
    );
    expect(screen.getByRole("dialog")).toBeInTheDocument();
  });
});
