import { render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, test, vi } from "vitest";

import type { Result, Streak } from "@/lib/api";

const fake = vi.hoisted(() => ({ streak: vi.fn() }));
vi.mock("@/lib/api", async (original) => ({
  ...(await original<typeof import("@/lib/api")>()),
  api: () => fake,
}));

import { StreakCounter, streakText } from "./streak-counter";

function answer(data: Streak): Result<Streak> {
  return { ok: true, data };
}

beforeEach(() => {
  fake.streak.mockReset();
});

describe("streakText", () => {
  test("reads the count in days, singular for one", () => {
    expect(streakText(0)).toBe("No days in a row yet");
    expect(streakText(1)).toBe("1 day in a row");
    expect(streakText(12)).toBe("12 days in a row");
  });
});

describe("StreakCounter", () => {
  test("shows the count of days in a row", async () => {
    fake.streak.mockResolvedValue(answer({ days: 4 }));
    render(<StreakCounter />);

    expect(await screen.findByTestId("streak-counter")).toHaveTextContent("4 days in a row");
  });

  test("asks for the count in the browser's time zone", async () => {
    fake.streak.mockResolvedValue(answer({ days: 1 }));
    render(<StreakCounter />);

    await screen.findByTestId("streak-counter");
    expect(fake.streak).toHaveBeenCalledWith(Intl.DateTimeFormat().resolvedOptions().timeZone);
  });

  test("shows a zero count without any warning", async () => {
    fake.streak.mockResolvedValue(answer({ days: 0 }));
    render(<StreakCounter />);

    expect(await screen.findByText("No days in a row yet")).toBeVisible();
    expect(screen.queryByRole("alert")).toBeNull();
    expect(screen.queryByText(/break/i)).toBeNull();
  });

  test("leaves the counter out when the count cannot be loaded", async () => {
    fake.streak.mockResolvedValue({
      ok: false,
      code: "unavailable",
      retryAfter: null,
      status: 503,
    });
    const { container } = render(<StreakCounter />);

    await vi.waitFor(() => expect(fake.streak).toHaveBeenCalled());
    expect(container).toBeEmptyDOMElement();
    expect(screen.queryByRole("alert")).toBeNull();
  });
});
