import { render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, test, vi } from "vitest";

import type { CurrentPlan, Result } from "@/lib/api";

const fake = vi.hoisted(() => ({ currentPlan: vi.fn() }));
vi.mock("@/lib/api", async (original) => ({
  ...(await original<typeof import("@/lib/api")>()),
  api: () => fake,
}));

import { PlanCard, kindLabel } from "./plan-card";

const PLAN_ID = "44444444-4444-4444-8444-444444444444";
const LIMITS = "55555555-5555-4555-8555-555555555555";
const DERIVATIVE = "66666666-6666-4666-8666-666666666666";

function current(next: CurrentPlan["next_day"]): Result<CurrentPlan | null> {
  const plan: CurrentPlan = {
    plan: {
      id: PLAN_ID,
      run_id: null,
      status: "accepted",
      goal: "Learn derivatives",
      due_on: "2026-12-17",
      daily_minutes: 60,
      start_on: "2026-12-15",
      accepted_at: "2026-12-15T09:00:00Z",
      days: [{ day: 1, on: "2026-12-15", items: [] }, { day: 2, on: "2026-12-16", items: [] }],
    },
    next_day: next,
  };
  return { ok: true, data: plan };
}

const DAY_ONE = {
  day: 1,
  on: "2026-12-15",
  items: [
    { concept_id: LIMITS, name: "Limits", kind: "review", minutes: 15 },
    { concept_id: DERIVATIVE, name: "Derivative", kind: "learn", minutes: 30 },
  ],
};

beforeEach(() => {
  fake.currentPlan.mockReset();
});

describe("kindLabel", () => {
  test("names a learn item and a review in words", () => {
    expect(kindLabel("learn")).toBe("Learn");
    expect(kindLabel("review")).toBe("Review");
  });
});

describe("PlanCard", () => {
  test("shows the plan's day to do now, its items and their minutes", async () => {
    fake.currentPlan.mockResolvedValue(current(DAY_ONE));
    render(<PlanCard />);

    expect(await screen.findByRole("heading", { name: "Today in your plan" })).toBeVisible();
    const card = screen.getByTestId("plan-card");
    expect(card).toHaveTextContent("Day 1 of 2, about 45 min");
    expect(card).toHaveTextContent("Review: Limits");
    expect(card).toHaveTextContent("Learn: Derivative");
    expect(card).toHaveTextContent("30 min");
  });

  test("is left out when no plan is accepted", async () => {
    fake.currentPlan.mockResolvedValue({ ok: true, data: null });
    render(<PlanCard />);

    await vi.waitFor(() => expect(fake.currentPlan).toHaveBeenCalled());
    expect(screen.queryByTestId("plan-card")).toBeNull();
  });

  test("is left out when no day of the plan falls from today on", async () => {
    fake.currentPlan.mockResolvedValue(current(null));
    render(<PlanCard />);

    await vi.waitFor(() => expect(fake.currentPlan).toHaveBeenCalled());
    expect(screen.queryByTestId("plan-card")).toBeNull();
  });

  test("is left out, without an error, when the plan cannot be loaded", async () => {
    fake.currentPlan.mockResolvedValue({
      ok: false,
      code: "unavailable",
      retryAfter: null,
      status: 503,
    });
    render(<PlanCard />);

    await vi.waitFor(() => expect(fake.currentPlan).toHaveBeenCalled());
    expect(screen.queryByTestId("plan-card")).toBeNull();
    expect(screen.queryByRole("alert")).toBeNull();
  });
});
