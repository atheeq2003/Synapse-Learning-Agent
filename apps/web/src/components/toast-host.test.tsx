import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";

import { TOAST_LIFETIME_MS, ToastHost } from "./toast-host";
import { clearToasts, pushToast } from "@/lib/toast";

beforeEach(() => vi.useFakeTimers());
afterEach(() => {
  cleanup();
  clearToasts();
  vi.useRealTimers();
});

const toast = (message: string, actions: string[] = []) => ({ message, actions });

test("the host is a polite live region that shows a pushed toast", () => {
  render(<ToastHost />);
  expect(screen.getByLabelText("Notifications").getAttribute("aria-live")).toBe("polite");
  act(() => pushToast(toast("Too many requests. Try again in 3 s.")));
  expect(screen.getByText("Too many requests. Try again in 3 s.")).toBeTruthy();
});

test("the dismiss button removes the toast", () => {
  render(<ToastHost />);
  act(() => pushToast(toast("One")));
  fireEvent.click(screen.getByRole("button", { name: "Dismiss" }));
  expect(screen.queryByText("One")).toBeNull();
});

test("a toast goes away by itself", () => {
  render(<ToastHost />);
  act(() => pushToast(toast("Soon gone")));
  act(() => vi.advanceTimersByTime(TOAST_LIFETIME_MS + 1));
  expect(screen.queryByText("Soon gone")).toBeNull();
});

test("no more than three stack; the oldest leaves first", () => {
  render(<ToastHost />);
  act(() => {
    for (const m of ["a", "b", "c", "d"]) pushToast(toast(m));
  });
  expect(screen.queryByText("a")).toBeNull();
  expect(screen.getAllByRole("status")).toHaveLength(3);
});

test("the same message is not shown twice", () => {
  render(<ToastHost />);
  act(() => {
    pushToast(toast("same"));
    pushToast(toast("same"));
  });
  expect(screen.getAllByText("same")).toHaveLength(1);
});

test("actions are listed under the message", () => {
  render(<ToastHost />);
  act(() => pushToast(toast("Budget", ["Add your own key", "Self-host"])));
  expect(screen.getByText("Add your own key · Self-host")).toBeTruthy();
});
