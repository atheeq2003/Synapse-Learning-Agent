import { render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, test, vi } from "vitest";

import type { Result, StudyPlan } from "@/lib/api";

const fake = vi.hoisted(() => ({ plan: vi.fn(), acceptPlan: vi.fn(), discardPlan: vi.fn() }));
vi.mock("@/lib/api", async (original) => ({
  ...(await original<typeof import("@/lib/api")>()),
  api: () => fake,
}));
vi.mock("next/navigation", () => ({ useParams: () => ({ plan: PLAN }) }));

import { PlanScreen, askAgainHref } from "./plan-screen";

const PLAN = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa";
const LIMITS = "55555555-5555-4555-8555-555555555555";
const DERIVATIVE = "66666666-6666-4666-8666-666666666666";

function plan(status: StudyPlan["status"]): StudyPlan {
  return {
    id: PLAN,
    run_id: null,
    status,
    goal: "Learn derivatives",
    due_on: "2027-01-10",
    daily_minutes: 60,
    start_on: "2026-12-15",
    accepted_at: status === "accepted" ? "2026-12-15T09:00:00Z" : null,
    days: [
      {
        day: 1,
        on: "2026-12-15",
        items: [
          { concept_id: LIMITS, name: "Limits", kind: "review", minutes: 15 },
          { concept_id: DERIVATIVE, name: "Derivative", kind: "learn", minutes: 30 },
        ],
      },
      { day: 2, on: "2026-12-16", items: [{ concept_id: DERIVATIVE, name: "Derivative", kind: "learn", minutes: 40 }] },
    ],
  };
}

const ok = (value: StudyPlan): Result<StudyPlan> => ({ ok: true, data: value });

beforeEach(() => {
  fake.plan.mockReset().mockResolvedValue(ok(plan("proposed")));
  fake.acceptPlan.mockReset();
  fake.discardPlan.mockReset();
});

describe("PlanScreen", () => {
  test("days are cards in the order the API sent, with reviews marked", async () => {
    render(<PlanScreen />);
    const days = await screen.findAllByTestId("plan-day");
    expect(days).toHaveLength(2);
    expect(days[0]).toHaveTextContent("Day 1");
    expect(days[0]).toHaveTextContent("Review");
    expect(days[0]).toHaveTextContent("Limits");
    expect(days[1]).toHaveTextContent("Learn");
    expect(fake.plan).toHaveBeenCalledWith(PLAN);
  });

  test("a proposed plan offers Accept, Discard and Ask again", async () => {
    render(<PlanScreen />);
    expect(await screen.findByRole("button", { name: "Accept" })).toBeEnabled();
    expect(screen.getByRole("button", { name: "Discard" })).toBeEnabled();
    expect(screen.getByRole("link", { name: "Ask again" })).toHaveAttribute("href", askAgainHref(plan("proposed")));
  });

  test("accepting shows the plan as accepted and hides the actions", async () => {
    fake.acceptPlan.mockResolvedValue(ok(plan("accepted")));
    render(<PlanScreen />);
    (await screen.findByRole("button", { name: "Accept" })).click();
    await waitFor(() => expect(screen.getByTestId("plan-status")).toHaveTextContent("Accepted."));
    expect(screen.queryByRole("button", { name: "Accept" })).toBeNull();
    expect(fake.acceptPlan).toHaveBeenCalledWith(PLAN);
  });

  test("discarding keeps the plan and offers Ask again", async () => {
    fake.discardPlan.mockResolvedValue(ok(plan("discarded")));
    render(<PlanScreen />);
    (await screen.findByRole("button", { name: "Discard" })).click();
    await waitFor(() => expect(screen.getByTestId("plan-status")).toHaveTextContent("This plan was discarded."));
    expect(screen.getByRole("link", { name: "Ask again" })).toBeVisible();
    expect(screen.queryByRole("button", { name: "Accept" })).toBeNull();
  });

  test("a failed accept says so and keeps the plan proposed", async () => {
    fake.acceptPlan.mockResolvedValue({ ok: false, code: "unknown", retryAfter: null, status: 500 });
    render(<PlanScreen />);
    (await screen.findByRole("button", { name: "Accept" })).click();
    expect(await screen.findByRole("alert")).toHaveTextContent("Something went wrong. Try again.");
    expect(screen.getByRole("button", { name: "Accept" })).toBeEnabled();
  });

  test("a plan that cannot be loaded says so", async () => {
    fake.plan.mockResolvedValue({ ok: false, code: "not_found", retryAfter: null, status: 404 });
    render(<PlanScreen />);
    expect(await screen.findByRole("alert")).toHaveTextContent("Something went wrong. Try again.");
  });
});
