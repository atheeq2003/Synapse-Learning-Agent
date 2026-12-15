// The words an agent run shows: the route chips, the steps in plain language, and the reason a run
// ended early. Microcopy follows the Voice and Tone rules: short, direct, no exclamation marks, no
// tool names, ids or raw output. Pure, so the tests need no browser.

export const ROUTE_LABELS: Readonly<Record<string, string>> = {
  map: "Map",
  planner: "Plan",
  tutor: "Tutor",
};

const SPECIALIST_STEPS: Readonly<Record<string, string>> = {
  map: "Exploring the topic…",
  planner: "Building your plan…",
  tutor: "Thinking about how to explain it…",
};

const TOOL_STEPS: Readonly<Record<string, string>> = {
  prerequisite_states: "Checking what you already know…",
  open_misconceptions: "Looking for mix-ups to clear up…",
  search_concepts: "Searching shared concepts…",
  read_edges: "Looking at how concepts connect…",
  read_base_map: "Looking at your map…",
  check_cycle: "Checking that the order holds…",
  concept_notes: "Reading your notes…",
  due_reviews: "Checking what's due…",
  checked_question: "Choosing a check question…",
  find_relate_candidates: "Finding something you already know to build on…",
};

/** The plain line for a model turn of one specialist. */
export function specialistStep(specialist: string): string {
  return SPECIALIST_STEPS[specialist] ?? "Working on it…";
}

/** The plain line for one tool a specialist used. Unknown names read as a general lookup. */
export function toolStep(tool: string): string {
  return TOOL_STEPS[tool] ?? "Looking things up…";
}

export const UNROUTABLE_TEXT =
  "Synapse can't help with that here. Try a topic to learn, a concept to explain or a plan for a goal.";

export const CANCELLED_TEXT = "Stopped: you cancelled.";

const STOP_TEXT: Readonly<Record<string, string>> = {
  done: "Finished.",
  max_steps: "Stopped at the step limit.",
  budget: "Stopped: your budget for this month is spent.",
  deadline: "Stopped: it took longer than the time limit.",
  repeat: "Stopped: it was repeating itself.",
  refused: "Stopped: the result did not pass the checks.",
  breaker_open: "Stopped: Synapse has reached its spending limit for today.",
  unroutable: UNROUTABLE_TEXT,
  error: "Stopped: something went wrong. Nothing was lost.",
};

const NEXT_STEP: Readonly<Record<string, string>> = {
  max_steps: "Ask again with a narrower request to get a full answer.",
  budget: "Add your own key, or self-host, to keep going.",
  deadline: "Ask again with a narrower request.",
  repeat: "Ask again with a clearer request.",
  refused: "Ask again with more detail.",
  breaker_open: "Cached maps, threads and reviews still work. Try again tomorrow.",
  unroutable: "Try a topic to learn, a concept to explain or a plan for a goal.",
  error: "Try again in a moment.",
};

/** The reason a run stopped, in plain words. A learner's own cancel reads as a cancel. */
export function stopText(reason: string, cancelled: boolean): string {
  if (cancelled) return CANCELLED_TEXT;
  return STOP_TEXT[reason] ?? STOP_TEXT.error ?? "";
}

/** What the learner can do next after a run stopped early; null when there is nothing to do. */
export function nextStepText(reason: string, cancelled: boolean): string | null {
  if (cancelled || reason === "done") return null;
  return NEXT_STEP[reason] ?? NEXT_STEP.error ?? null;
}

/** The copy for a run that could not start (the POST answered with a problem). */
export type StartFailure = {
  message: string;
  /** Actions offered with the message, in the order shown. */
  actions: readonly string[];
  /** True when nothing more can be started today, so the box is disabled. */
  dailyLimit: boolean;
};

export function startFailure(code: string, resetsAt: string | null = null): StartFailure {
  switch (code) {
    case "budget_exceeded":
      return {
        message: "This month's budget would be exceeded. Nothing was started.",
        actions: ["Add your own key", "Self-host"],
        dailyLimit: false,
      };
    case "breaker_open":
      return {
        message: "Synapse has reached its spending limit for today. Cached maps still work.",
        actions: [],
        dailyLimit: false,
      };
    case "agent_daily_limit":
      return {
        message: `You've used today's agent runs. ${resetText(resetsAt)}.`,
        actions: [],
        dailyLimit: true,
      };
    case "plan_deadline_passed":
      return { message: "Pick a deadline from today on.", actions: [], dailyLimit: false };
    case "validation_failed":
      return { message: "Check the request and try again.", actions: [], dailyLimit: false };
    default:
      return { message: "The run could not start. Try again.", actions: [], dailyLimit: false };
  }
}

/** "Resets at 00:00 UTC" from the reset instant, or a plain phrase when it is unknown. */
export function resetText(resetsAt: string | null): string {
  if (resetsAt === null) return "It resets at midnight UTC";
  const when = new Date(resetsAt);
  if (Number.isNaN(when.getTime())) return "It resets at midnight UTC";
  return `It resets at ${when.toISOString().slice(11, 16)} UTC`;
}

/** "3 of 10 runs left today", in words. */
export function runsLeftText(runsLeft: number, maxRuns: number): string {
  if (runsLeft <= 0) return `No runs left today (${maxRuns} a day)`;
  return `${runsLeft} of ${maxRuns} runs left today`;
}
