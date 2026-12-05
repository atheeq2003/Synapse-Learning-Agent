import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, test, vi } from "vitest";

vi.mock("next/navigation", () => ({
  useRouter: () => ({ replace: vi.fn() }),
  useSearchParams: () => new URLSearchParams(),
  usePathname: () => "/settings/delete-account",
}));

const fake = vi.hoisted(() => ({
  instance: vi.fn(),
  status: vi.fn(),
  usage: vi.fn(),
  me: vi.fn(),
  signOut: vi.fn(),
  requestDeletion: vi.fn(),
}));
vi.mock("@/lib/api", async (original) => ({
  ...(await original<typeof import("@/lib/api")>()),
  api: () => fake,
}));

import { DeleteAccount } from "./delete-account-screen";

const failure = (code: string, status = 422) => ({
  ok: false as const,
  code,
  retryAfter: null,
  status,
});

beforeEach(() => {
  vi.resetAllMocks();
});

async function openDialog() {
  const user = userEvent.setup();
  const onDeleted = vi.fn();
  render(<DeleteAccount onDeleted={onDeleted} />);
  await user.click(screen.getByRole("button", { name: "Delete account" }));
  return { user, onDeleted };
}

describe("delete account", () => {
  test("says what is lost and the deletion window", async () => {
    await openDialog();
    expect(screen.getByRole("dialog")).toHaveTextContent("within 24 hours");
    expect(screen.getByRole("dialog")).toHaveTextContent(
      "Everything in your account",
    );
  });

  test("the confirm button waits for the word", async () => {
    const { user } = await openDialog();
    const confirm = screen.getByRole("button", { name: "Delete my account" });
    expect(confirm).toBeDisabled();
    await user.type(screen.getByLabelText(/Type/), "delet");
    expect(confirm).toBeDisabled();
    await user.type(screen.getByLabelText(/Type/), "e");
    expect(confirm).toBeEnabled();
  });

  test("confirming sends the word and leaves for the landing page", async () => {
    fake.requestDeletion.mockResolvedValue({
      ok: true,
      data: { status: "deleting" },
    });
    const { user, onDeleted } = await openDialog();
    await user.type(screen.getByLabelText(/Type/), "delete");
    await user.click(screen.getByRole("button", { name: "Delete my account" }));
    await waitFor(() => expect(onDeleted).toHaveBeenCalledOnce());
    expect(fake.requestDeletion).toHaveBeenCalledWith("delete");
  });

  test("a refusal stays in the dialog with its message", async () => {
    fake.requestDeletion.mockResolvedValue(failure("network_error", 0));
    const { user, onDeleted } = await openDialog();
    await user.type(screen.getByLabelText(/Type/), "delete");
    await user.click(screen.getByRole("button", { name: "Delete my account" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Can't reach Synapse",
    );
    expect(onDeleted).not.toHaveBeenCalled();
    expect(
      screen.getByRole("button", { name: "Delete my account" }),
    ).toBeEnabled();
  });

  test("cancel closes the dialog and the next opening starts empty", async () => {
    const { user } = await openDialog();
    await user.type(screen.getByLabelText(/Type/), "dele");
    await user.click(screen.getByRole("button", { name: "Cancel" }));
    expect(screen.queryByRole("dialog")).toBeNull();
    await user.click(screen.getByRole("button", { name: "Delete account" }));
    expect(screen.getByLabelText(/Type/)).toHaveValue("");
    expect(fake.requestDeletion).not.toHaveBeenCalled();
  });
});
