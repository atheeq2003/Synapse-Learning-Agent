import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, test, vi } from "vitest";

import type { AgentAllowance, Result } from "@/lib/api";

const fake = vi.hoisted(() => ({
  agentAllowance: vi.fn(),
  startAgentRun: vi.fn(),
  agentRun: vi.fn(),
  cancelAgentRun: vi.fn(),
}));
vi.mock("@/lib/api", async (original) => ({
  ...(await original<typeof import("@/lib/api")>()),
  api: () => fake,
}));

import { AskBox, EXAMPLES, defaultDueOn, initialFromQuery, todayOn } from "./ask-box";

const RUN = "99999999-9999-4999-8999-999999999999";

const OPEN: AgentAllowance = {
  available: true,
  runs_left: 9,
  max_runs: 10,
  resets_at: "2027-01-01T00:00:00Z",
};

function allowance(value: AgentAllowance): Result<AgentAllowance> {
  return { ok: true, data: value };
}

/** A source that never emits: the ask box tests check the form, not the run. */
const quietSource = () => ({
  readyState: 1,
  onopen: null,
  onerror: null,
  addEventListener: vi.fn(),
  close: vi.fn(),
});

beforeEach(() => {
  fake.agentAllowance.mockReset();
  fake.startAgentRun.mockReset();
  fake.agentRun.mockReset().mockResolvedValue({ ok: true, data: {} });
  fake.cancelAgentRun.mockReset();
  window.history.replaceState(null, "", "/");
});

describe("the ask box's visibility", () => {
  test("is hidden when the learner may not start runs (demo, or agents off)", async () => {
    fake.agentAllowance.mockResolvedValue(allowance({ ...OPEN, available: false }));
    render(<AskBox />);
    await waitFor(() => expect(fake.agentAllowance).toHaveBeenCalled());
    expect(screen.queryByTestId("ask-box")).toBeNull();
  });

  test("is hidden when the allowance cannot be read", async () => {
    fake.agentAllowance.mockResolvedValue({ ok: false, code: "network_error", retryAfter: null, status: 0 });
    render(<AskBox />);
    await waitFor(() => expect(fake.agentAllowance).toHaveBeenCalled());
    expect(screen.queryByTestId("ask-box")).toBeNull();
  });
});

describe("the open ask box", () => {
  test("shows the examples and the runs left today", async () => {
    fake.agentAllowance.mockResolvedValue(allowance(OPEN));
    render(<AskBox createSource={() => quietSource()} />);
    expect(await screen.findByText("9 of 10 runs left today")).toBeVisible();
    const group = screen.getByRole("group", { name: "Examples" });
    for (const example of EXAMPLES) {
      expect(group).toHaveTextContent(example);
    }
  });

  test("an example fills the field", async () => {
    fake.agentAllowance.mockResolvedValue(allowance(OPEN));
    render(<AskBox createSource={() => quietSource()} />);
    fireEvent.click(await screen.findByRole("button", { name: "Explain backpropagation" }));
    expect(screen.getByLabelText("What do you want to do?")).toHaveValue("Explain backpropagation");
  });

  test("submitting starts a run with the request and the plan dates, then shows its activity", async () => {
    fake.agentAllowance.mockResolvedValue(allowance(OPEN));
    fake.startAgentRun.mockResolvedValue({ ok: true, data: { run_id: RUN, status: "queued" } });
    render(<AskBox createSource={() => quietSource()} />);
    fireEvent.change(await screen.findByLabelText("What do you want to do?"), {
      target: { value: "  Learn derivatives  " },
    });
    fireEvent.click(screen.getByRole("button", { name: "Ask" }));
    await waitFor(() => expect(fake.startAgentRun).toHaveBeenCalled());
    const [request, key, plan] = fake.startAgentRun.mock.calls[0] as [string, string, unknown];
    expect(request).toBe("Learn derivatives");
    expect(key).toMatch(/^[A-Za-z0-9_-]{8,64}$/);
    expect(plan).toEqual({ due_on: defaultDueOn(), daily_minutes: 60 });
    expect(await screen.findByTestId("activity-panel")).toBeVisible();
  });

  test("a spent budget says so, names the two ways out, and keeps the box open", async () => {
    fake.agentAllowance.mockResolvedValue(allowance(OPEN));
    fake.startAgentRun.mockResolvedValue({ ok: false, code: "budget_exceeded", retryAfter: null, status: 402 });
    render(<AskBox createSource={() => quietSource()} />);
    fireEvent.change(await screen.findByLabelText("What do you want to do?"), { target: { value: "Learn" } });
    fireEvent.click(screen.getByRole("button", { name: "Ask" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("This month's budget would be exceeded.");
    expect(screen.getByRole("alert")).toHaveTextContent("Add your own key · Self-host");
    expect(screen.getByLabelText("What do you want to do?")).toBeEnabled();
  });

  test("an open breaker says cached maps still work", async () => {
    fake.agentAllowance.mockResolvedValue(allowance(OPEN));
    fake.startAgentRun.mockResolvedValue({ ok: false, code: "breaker_open", retryAfter: null, status: 503 });
    render(<AskBox createSource={() => quietSource()} />);
    fireEvent.change(await screen.findByLabelText("What do you want to do?"), { target: { value: "Learn" } });
    fireEvent.click(screen.getByRole("button", { name: "Ask" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Cached maps still work.");
  });

  test("the daily limit says when it resets and disables the box", async () => {
    fake.agentAllowance.mockResolvedValue(allowance(OPEN));
    fake.startAgentRun.mockResolvedValue({ ok: false, code: "agent_daily_limit", retryAfter: 3600, status: 429 });
    render(<AskBox createSource={() => quietSource()} />);
    fireEvent.change(await screen.findByLabelText("What do you want to do?"), { target: { value: "Learn" } });
    fireEvent.click(screen.getByRole("button", { name: "Ask" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("It resets at 00:00 UTC.");
    expect(screen.getByLabelText("What do you want to do?")).toBeDisabled();
    expect(screen.getByRole("button", { name: "Ask" })).toBeDisabled();
  });

  test("with no runs left today the box starts disabled and says when it resets", async () => {
    fake.agentAllowance.mockResolvedValue(allowance({ ...OPEN, runs_left: 0 }));
    render(<AskBox createSource={() => quietSource()} />);
    expect(await screen.findByText("You've used 10 runs today. It resets at 00:00 UTC.")).toBeVisible();
    expect(screen.getByLabelText("What do you want to do?")).toBeDisabled();
  });

  test("a plan's deadline must be in the minutes range the API accepts", async () => {
    fake.agentAllowance.mockResolvedValue(allowance(OPEN));
    render(<AskBox createSource={() => quietSource()} />);
    fireEvent.change(await screen.findByLabelText("What do you want to do?"), { target: { value: "Plan" } });
    fireEvent.change(screen.getByLabelText("Minutes a day"), { target: { value: "5" } });
    expect(screen.getByRole("button", { name: "Ask" })).toBeDisabled();
  });
});

describe("prefilled from the plan view's Ask again", () => {
  test("the address carries the goal and the dates, and the box shows them", async () => {
    window.history.replaceState(null, "", "/?ask=Learn%20limits&due=2027-02-01&minutes=45#ask");
    fake.agentAllowance.mockResolvedValue(allowance(OPEN));
    render(<AskBox createSource={() => quietSource()} />);
    expect(await screen.findByLabelText("What do you want to do?")).toHaveValue("Learn limits");
    expect(screen.getByLabelText("Minutes a day")).toHaveValue(45);
    expect(screen.getByLabelText("Finish by")).toHaveValue("2027-02-01");
  });

  test("reads the query into fields, and leaves what it does not name", () => {
    expect(initialFromQuery("?ask=Learn&minutes=30")).toEqual({ request: "Learn", dueOn: null, minutes: "30" });
    expect(initialFromQuery("")).toEqual({ request: "", dueOn: null, minutes: null });
  });

  test("today and the default deadline are UTC dates", () => {
    const now = new Date("2026-12-15T23:30:00Z");
    expect(todayOn(now)).toBe("2026-12-15");
    expect(defaultDueOn(now)).toBe("2026-12-29");
  });
});
