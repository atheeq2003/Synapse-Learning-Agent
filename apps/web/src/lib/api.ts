// The web side of the API: the generated client plus what a browser needs on top of it.
// Every `/v1` call goes through here. It adds the CSRF header to unsafe requests and turns a 401
// while signed in into a redirect to the sign-in page. It never reads or issues tokens.
import {
  type ApiClient,
  type Problem,
  type components,
  createApiClient,
} from "@synapse/api-client";

import { API_BASE_URL } from "@/lib/config";
import { toastFor } from "@/lib/messages";
import { pushToast } from "@/lib/toast";

export type Instance = components["schemas"]["Instance"];
export type Me = components["schemas"]["Me"];
export type SessionItem = components["schemas"]["SessionItem"];
export type SessionList = components["schemas"]["SessionList"];
export type AccessLogEvent = components["schemas"]["EventItem"];
export type AccessLogPage = components["schemas"]["EventList"];
export type TopicList = components["schemas"]["TopicList"];
export type TopicListItem = components["schemas"]["TopicListItem"];
export type StateCounts = components["schemas"]["StateCountsOut"];
export type Usage = components["schemas"]["Usage"];
export type Status = components["schemas"]["Status"];
export type TopicResolved = components["schemas"]["TopicResolved"];
export type CalibrationSaved = components["schemas"]["CalibrationSaved"];
export type VerificationOut = components["schemas"]["VerificationOut"];
export type DontKnowOut = components["schemas"]["DontKnowOut"];
export type QuickCheckOut = components["schemas"]["QuickCheckOut"];
export type QuickCheckAnswerOut = components["schemas"]["QuickCheckAnswerOut"];
export type ExplainBackOut = components["schemas"]["ExplainBackOut"];
export type AnswerResult = components["schemas"]["AnswerResult"];
export type ProbeOffer = components["schemas"]["ProbeOffer"];
export type ProbeOut = components["schemas"]["ProbeOut"];
export type ExtensionStarted = components["schemas"]["ExtensionStarted"];
export type ThreadOut = components["schemas"]["ThreadOut"];
export type MessageOut = components["schemas"]["MessageOut"];
export type RatingOut = components["schemas"]["RatingOut"];
export type MemoryList = components["schemas"]["MemoryList"];
export type MemoryItem = components["schemas"]["MemoryItem"];
export type MemoryNote = components["schemas"]["MemoryNote"];
export type MemoryNotes = components["schemas"]["MemoryNotes"];
export type NotesDeleted = components["schemas"]["NotesDeleted"];
export type ScoreExplanation = components["schemas"]["ScoreExplanation"];
export type ScoreEvent = ScoreExplanation["events"][number];
export type ReviewSession = components["schemas"]["ReviewSessionOut"];
export type ReviewItem = ReviewSession["items"][number];
export type ReviewSummary = components["schemas"]["ReviewSummaryOut"];
export type ReviewAnswer = components["schemas"]["ReviewAnswerOut"];
export type RefreshOffer = components["schemas"]["RefreshOfferOut"];
export type RefreshReview = components["schemas"]["RefreshReviewOut"];
export type Dashboard = components["schemas"]["DashboardOut"];
export type NextStep = Dashboard["next_steps"][number];
export type GuidedStep = Dashboard["guided"][number];
export type Streak = components["schemas"]["StreakOut"];
export type CurrentPlan = components["schemas"]["CurrentPlanResponse"];
export type StudyPlan = components["schemas"]["PlanResponse"];
export type AgentAllowance = components["schemas"]["Allowance"];
export type AgentRunStarted = components["schemas"]["RunStarted"];
export type AgentRunState = components["schemas"]["RunState"];
export type GraphCluster = Dashboard["graph"][number];
export type GraphNode = GraphCluster["concepts"][number];
export type PendingGrade = Dashboard["pending_grades"][number];
export type ExportStatus = components["schemas"]["ExportStatus"];
export type ResetStatus = components["schemas"]["ResetStatus"];
export type LearnerKey = components["schemas"]["KeyOut"];
export type Reminders = components["schemas"]["RemindersOut"];
export type RemindersPatch = components["schemas"]["RemindersPatch"];
export type OAuthProvider = Instance["oauth_providers"][number];

export const CSRF_COOKIE = "synapse_csrf";
export const CSRF_HEADER = "X-Synapse-CSRF";
export const SIGNED_OUT_REASON = "signed_out";
export const SIGN_IN_PATH = "/sign-in";

const SAFE_METHODS = new Set(["GET", "HEAD", "OPTIONS"]);

/** What a call returned: its data, or the problem (with the wait in seconds when rate limited). */
export type Result<T> =
  | { ok: true; data: T }
  | { ok: false; code: string; retryAfter: number | null; status: number };

export type WebApiOptions = {
  baseUrl?: string;
  /** Where a 401 while signed in sends the browser. */
  redirect?: (path: string) => void;
  /** The value of a cookie the page's script may read. */
  readCookie?: (name: string) => string | undefined;
};

export function readBrowserCookie(name: string): string | undefined {
  if (typeof document === "undefined") return undefined;
  for (const part of document.cookie.split("; ")) {
    const [key, ...rest] = part.split("=");
    if (key === name) return decodeURIComponent(rest.join("="));
  }
  return undefined;
}

function goTo(path: string): void {
  window.location.assign(path);
}

export function createWebApi(options: WebApiOptions = {}) {
  const redirect = options.redirect ?? goTo;
  const readCookie = options.readCookie ?? readBrowserCookie;
  const client: ApiClient = createApiClient(options.baseUrl ?? API_BASE_URL);
  let signedIn = false;

  client.use({
    onRequest({ request }) {
      if (!SAFE_METHODS.has(request.method.toUpperCase())) {
        const token = readCookie(CSRF_COOKIE);
        if (token) request.headers.set(CSRF_HEADER, token);
      }
      return request;
    },
    onResponse({ response }) {
      // Only a session that was working can be "signed out from another session".
      if (response.status === 401 && signedIn) {
        signedIn = false;
        redirect(`${SIGN_IN_PATH}?reason=${SIGNED_OUT_REASON}`);
      }
      return response;
    },
  });

  async function toResult<T>(
    call: Promise<{ data?: T; error?: unknown; response: Response }>,
  ): Promise<Result<T>> {
    try {
      const { data, error, response } = await call;
      if (response.ok) return { ok: true, data: data as T };
      const problem = error as Partial<Problem> | undefined;
      const wait = Number.parseInt(
        response.headers.get("Retry-After") ?? "",
        10,
      );
      const failure = {
        ok: false as const,
        code: problem?.code ?? "unknown",
        retryAfter: Number.isFinite(wait) ? wait : null,
        status: response.status,
      };
      // The one place a refusal for rate or budget becomes a toast, for every screen.
      const toast = toastFor(failure);
      if (toast !== null) pushToast(toast);
      return failure;
    } catch {
      return { ok: false, code: "network_error", retryAfter: null, status: 0 };
    }
  }

  return {
    /** True once a call showed a working session; a later 401 then redirects. */
    get signedIn() {
      return signedIn;
    },
    instance: () => toResult<Instance>(client.GET("/v1/instance")),
    async me(): Promise<Result<Me>> {
      const result = await toResult<Me>(client.GET("/v1/me"));
      // Only a 401 means the session is gone; a transient failure leaves the flag alone.
      if (result.ok) signedIn = true;
      else if (result.status === 401) signedIn = false;
      return result;
    },
    async signIn(email: string, password: string): Promise<Result<Me>> {
      const result = await toResult<Me>(
        client.POST("/v1/auth/sign-in", { body: { email, password } }),
      );
      if (result.ok) signedIn = true;
      return result;
    },
    /** Opens the demo account for a visitor, with no form. Sets the session cookies on success. */
    async startDemo(): Promise<Result<Me>> {
      const result = await toResult<Me>(client.POST("/v1/auth/demo"));
      if (result.ok) signedIn = true;
      return result;
    },
    signUp: (email: string, password: string) =>
      toResult<unknown>(
        client.POST("/v1/auth/sign-up", { body: { email, password } }),
      ),
    async signOut(): Promise<Result<unknown>> {
      const result = await toResult<unknown>(
        client.POST("/v1/auth/sign-out", {
          // Declared as a required header; the request hook sets the same value.
          params: {
            header: { "X-Synapse-CSRF": readCookie(CSRF_COOKIE) ?? "" },
          },
        }),
      );
      // A failed sign-out leaves the session alive, so a later 401 must still redirect.
      if (result.ok || result.status === 401) signedIn = false;
      return result;
    },
    sessions: (cursor?: string | null) =>
      toResult<SessionList>(
        client.GET("/v1/sessions", {
          params: { query: cursor ? { cursor } : {} },
        }),
      ),
    /** The signed-in user's own security events, newest first. Pass `next_cursor` to go on. */
    accessLog: (cursor?: string | null) =>
      toResult<AccessLogPage>(
        client.GET("/v1/audit/events", {
          params: { query: cursor ? { cursor } : {} },
        }),
      ),
    revokeSession: (sessionId: string) =>
      toResult<unknown>(
        client.DELETE("/v1/sessions/{session_id}", {
          params: {
            path: { session_id: sessionId },
            header: { "X-Synapse-CSRF": readCookie(CSRF_COOKIE) ?? "" },
          },
        }),
      ),
    /** Delete the account: the API ends every session and removes the data within 24 hours. */
    async requestDeletion(confirm: string): Promise<Result<unknown>> {
      const result = await toResult<unknown>(
        client.POST("/v1/me/deletion", {
          body: { confirm },
          params: {
            header: { "X-Synapse-CSRF": readCookie(CSRF_COOKIE) ?? "" },
          },
        }),
      );
      // The session is gone on purpose: a later 401 must not redirect to "signed out".
      if (result.ok) signedIn = false;
      return result;
    },
    createTopic: (text: string) =>
      toResult<TopicResolved>(
        client.POST("/v1/topics", {
          body: { text },
          params: {
            header: { "X-Synapse-CSRF": readCookie(CSRF_COOKIE) ?? "" },
          },
        }),
      ),
    chooseSense: (topicId: string, index: number) =>
      toResult<TopicResolved>(
        client.POST("/v1/topics/{topic_id}/sense", {
          body: { index },
          params: {
            path: { topic_id: topicId },
            header: { "X-Synapse-CSRF": readCookie(CSRF_COOKIE) ?? "" },
          },
        }),
      ),
    saveCalibration: (topicId: string, answers: Record<string, string>) =>
      toResult<CalibrationSaved>(
        client.PUT("/v1/topics/{topic_id}/calibration", {
          body: { answers },
          params: {
            path: { topic_id: topicId },
            header: { "X-Synapse-CSRF": readCookie(CSRF_COOKIE) ?? "" },
          },
        }),
      ),
    /** Ask again for a topic's map after `map.failed`; the stream then carries the new build. */
    retryMap: (topicId: string) =>
      toResult<TopicResolved>(
        client.POST("/v1/topics/{topic_id}/map/retry", {
          params: {
            path: { topic_id: topicId },
            header: { "X-Synapse-CSRF": readCookie(CSRF_COOKIE) ?? "" },
          },
        }),
      ),
    /** "I know this": records the self-report and starts a verification. State is unchanged. */
    knowThis: (conceptId: string) =>
      toResult<VerificationOut>(
        client.POST("/v1/concepts/{concept_id}/know", {
          body: { idempotency_key: crypto.randomUUID() },
          params: {
            path: { concept_id: conceptId },
            header: { "X-Synapse-CSRF": readCookie(CSRF_COOKIE) ?? "" },
          },
        }),
      ),
    /** "I don't know this": the API puts the concept back on the learning path at once. */
    dontKnowThis: (conceptId: string) =>
      toResult<DontKnowOut>(
        client.POST("/v1/concepts/{concept_id}/dont-know", {
          body: { idempotency_key: crypto.randomUUID() },
          params: {
            path: { concept_id: conceptId },
            header: { "X-Synapse-CSRF": readCookie(CSRF_COOKIE) ?? "" },
          },
        }),
      ),
    verification: (id: string) =>
      toResult<VerificationOut>(
        client.GET("/v1/verifications/{verification_id}", {
          params: { path: { verification_id: id } },
        }),
      ),
    /** "Skip check": ends the verification; no state changes. */
    dropVerification: (id: string) =>
      toResult<VerificationOut>(
        client.DELETE("/v1/verifications/{verification_id}", {
          params: {
            path: { verification_id: id },
            header: { "X-Synapse-CSRF": readCookie(CSRF_COOKIE) ?? "" },
          },
        }),
      ),
    /** "Check me": starts a quick check of 3 to 5 questions on the concept. State is unchanged. */
    startQuickCheck: (conceptId: string) =>
      toResult<QuickCheckOut>(
        client.POST("/v1/concepts/{concept_id}/quick-check", {
          body: { idempotency_key: crypto.randomUUID() },
          params: {
            path: { concept_id: conceptId },
            header: { "X-Synapse-CSRF": readCookie(CSRF_COOKIE) ?? "" },
          },
        }),
      ),
    quickCheck: (id: string) =>
      toResult<QuickCheckOut>(
        client.GET("/v1/quick-checks/{check_id}", {
          params: { path: { check_id: id } },
        }),
      ),
    /** Answer one question of the check; the answer is graded in code and recorded as evidence. */
    answerQuickCheck: (
      checkId: string,
      questionId: string,
      selectedIndex: number,
      confidence: "sure" | "unsure",
    ) =>
      toResult<QuickCheckAnswerOut>(
        client.POST("/v1/quick-checks/{check_id}/questions/{question_id}/answer", {
          body: {
            idempotency_key: crypto.randomUUID(),
            selected_index: selectedIndex,
            confidence,
          },
          params: {
            path: { check_id: checkId, question_id: questionId },
            header: { "X-Synapse-CSRF": readCookie(CSRF_COOKIE) ?? "" },
          },
        }),
      ),
    /** "Skip check": ends the quick check. Answers already given stay; nothing else changes. */
    dropQuickCheck: (id: string) =>
      toResult<QuickCheckOut>(
        client.DELETE("/v1/quick-checks/{check_id}", {
          params: {
            path: { check_id: id },
            header: { "X-Synapse-CSRF": readCookie(CSRF_COOKIE) ?? "" },
          },
        }),
      ),
    /** "Explain it back": the explanation is graded against the concept's key points. Nothing is
     * recorded when grading cannot run. The key makes a retry of the same text safe: the caller
     * keeps it for one text and sends a new one when the text changes. */
    explainBack: (conceptId: string, text: string, idempotencyKey: string) =>
      toResult<ExplainBackOut>(
        client.POST("/v1/concepts/{concept_id}/explain-back", {
          body: { idempotency_key: idempotencyKey, text },
          params: {
            path: { concept_id: conceptId },
            header: { "X-Synapse-CSRF": readCookie(CSRF_COOKIE) ?? "" },
          },
        }),
      ),
    /** Is the 60-second check ready? */
    probeOffer: (topicId: string) =>
      toResult<ProbeOffer>(
        client.GET("/v1/topics/{topic_id}/probe", {
          params: { path: { topic_id: topicId } },
        }),
      ),
    /** "More depth" below a concept on this map. `running` streams its children; `done` means
     * the concept was already extended and the map has them. */
    startDepth: (topicId: string, conceptId: string, depth: number) =>
      toResult<ExtensionStarted>(
        client.POST("/v1/topics/{topic_id}/extensions", {
          body: { concept_id: conceptId, depth },
          params: {
            path: { topic_id: topicId },
            header: { "X-Synapse-CSRF": readCookie(CSRF_COOKIE) ?? "" },
          },
        }),
      ),
    /** Start the check: the API picks the concepts and their questions. */
    startProbe: (topicId: string) =>
      toResult<ProbeOut>(
        client.POST("/v1/topics/{topic_id}/probe", {
          body: { idempotency_key: crypto.randomUUID() },
          params: {
            path: { topic_id: topicId },
            header: { "X-Synapse-CSRF": readCookie(CSRF_COOKIE) ?? "" },
          },
        }),
      ),
    probe: (id: string) =>
      toResult<ProbeOut>(
        client.GET("/v1/probes/{probe_id}", {
          params: { path: { probe_id: id } },
        }),
      ),
    /** "Skip check": ends the probe; what was recorded stays. */
    dropProbe: (id: string) =>
      toResult<ProbeOut>(
        client.DELETE("/v1/probes/{probe_id}", {
          params: {
            path: { probe_id: id },
            header: { "X-Synapse-CSRF": readCookie(CSRF_COOKIE) ?? "" },
          },
        }),
      ),
    answerQuestion: (
      questionId: string,
      answer: { index: number | null; text: string },
      probeId?: string,
      confidence?: "sure" | "unsure",
    ) =>
      toResult<AnswerResult>(
        client.POST("/v1/questions/{question_id}/answers", {
          body:
            answer.index !== null
              ? {
                  idempotency_key: crypto.randomUUID(),
                  selected_index: answer.index,
                  ...(probeId === undefined ? {} : { probe_id: probeId }),
                  ...(confidence === undefined ? {} : { confidence }),
                }
              : {
                  idempotency_key: crypto.randomUUID(),
                  text: answer.text,
                  ...(confidence === undefined ? {} : { confidence }),
                },
          params: {
            path: { question_id: questionId },
            header: { "X-Synapse-CSRF": readCookie(CSRF_COOKIE) ?? "" },
          },
        }),
      ),
    /** The review session now: the due reviews this session covers, each with one question. */
    reviewSession: () => toResult<ReviewSession>(client.GET("/v1/reviews")),
    /** The weak prerequisite to refresh before this concept, or no offer (`offer` is null). */
    refreshOffer: (conceptId: string) =>
      toResult<RefreshOffer>(
        client.GET("/v1/concepts/{concept_id}/refresh-offer", {
          params: { path: { concept_id: conceptId } },
        }),
      ),
    /** The one review of a prerequisite for its refresh; `item` is null when there is none now. */
    refreshReview: (conceptId: string) =>
      toResult<RefreshReview>(
        client.GET("/v1/concepts/{concept_id}/refresh-review", {
          params: { path: { concept_id: conceptId } },
        }),
      ),
    /** How many reviews are due now, and when the next one falls due (app rail, empty state). */
    reviewSummary: () => toResult<ReviewSummary>(client.GET("/v1/reviews/summary")),
    /** Grade one review. The API decides the state; `state` is the concept's state now. */
    answerReview: (
      conceptId: string,
      questionId: string,
      answer: { index: number | null; text: string },
      confidence: "sure" | "unsure",
    ) =>
      toResult<ReviewAnswer>(
        client.POST("/v1/reviews/{concept_id}/questions/{question_id}/answer", {
          body:
            answer.index !== null
              ? {
                  idempotency_key: crypto.randomUUID(),
                  selected_index: answer.index,
                  confidence,
                }
              : {
                  idempotency_key: crypto.randomUUID(),
                  text: answer.text,
                  confidence,
                },
          params: {
            path: { concept_id: conceptId, question_id: questionId },
            header: { "X-Synapse-CSRF": readCookie(CSRF_COOKIE) ?? "" },
          },
        }),
      ),
    /** The learner's tutor thread on a concept: the same one every time, created on first use. */
    openThread: (conceptId: string) =>
      toResult<ThreadOut>(
        client.POST("/v1/concepts/{concept_id}/thread", {
          params: {
            path: { concept_id: conceptId },
            header: { "X-Synapse-CSRF": readCookie(CSRF_COOKIE) ?? "" },
          },
        }),
      ),
    /** The learner's thread on a concept if it has one; never creates one (404 otherwise). */
    existingThread: (conceptId: string) =>
      toResult<ThreadOut>(
        client.GET("/v1/concepts/{concept_id}/thread", {
          params: { path: { concept_id: conceptId } },
        }),
      ),
    getThread: (threadId: string) =>
      toResult<ThreadOut>(
        client.GET("/v1/threads/{thread_id}", {
          params: { path: { thread_id: threadId } },
        }),
      ),
    /**
     * Send a message (or, with `retryMessageId`, retry a failed reply). The body of an ok result is
     * the `text/event-stream`; read it with `readTutorStream`.
     */
    sendMessage: (
      threadId: string,
      body: { content?: string; retryMessageId?: string },
      signal?: AbortSignal,
    ) =>
      toResult<ReadableStream<Uint8Array>>(
        client
          .POST("/v1/threads/{thread_id}/messages", {
            body: {
              content: body.content ?? null,
              retry_message_id: body.retryMessageId ?? null,
            },
            params: {
              path: { thread_id: threadId },
              header: { "X-Synapse-CSRF": readCookie(CSRF_COOKIE) ?? "" },
            },
            parseAs: "stream",
            signal,
          })
          .then(({ data, ...rest }) => ({ ...rest, data: data ?? undefined })),
      ),
    /** Say whether a finished tutor message (or one analogy block in it) helped. */
    rateMessage: (
      messageId: string,
      body: {
        rating: RatingOut["rating"];
        blockId: string | null;
        idempotencyKey: string;
      },
    ) =>
      toResult<RatingOut>(
        client.POST("/v1/messages/{message_id}/rating", {
          body: {
            rating: body.rating,
            block_id: body.blockId,
            idempotency_key: body.idempotencyKey,
          },
          params: {
            path: { message_id: messageId },
            header: { "X-Synapse-CSRF": readCookie(CSRF_COOKIE) ?? "" },
          },
        }),
      ),
    /** Call a reply's relate callout not helpful: that familiar concept is not used again here. */
    relateFeedback: (messageId: string, body: { idempotencyKey: string }) =>
      toResult<unknown>(
        client.POST("/v1/messages/{message_id}/relate-feedback", {
          body: { idempotency_key: body.idempotencyKey },
          params: {
            path: { message_id: messageId },
            header: { "X-Synapse-CSRF": readCookie(CSRF_COOKIE) ?? "" },
          },
        }),
      ),
    status: () => toResult<Status>(client.GET("/v1/status")),
    /** The learner's review reminder settings. */
    reminders: () => toResult<Reminders>(client.GET("/v1/reminders")),
    /** Save the fields given; the others keep their values. */
    saveReminders: (body: RemindersPatch) =>
      toResult<Reminders>(
        client.PATCH("/v1/reminders", {
          body,
          params: { header: { "X-Synapse-CSRF": readCookie(CSRF_COOKIE) ?? "" } },
        }),
      ),
    /** Turn reminders off from the signed link in a reminder email. No sign-in is needed. */
    unsubscribeReminders: (token: string) =>
      toResult<unknown>(client.POST("/v1/reminders/unsubscribe", { body: { token } })),
    usage: () => toResult<Usage>(client.GET("/v1/usage")),
    topics: () => toResult<TopicList>(client.GET("/v1/topics")),
    /** The home page: next steps, topics, the graph and the grades still waiting. */
    dashboard: () => toResult<Dashboard>(client.GET("/v1/dashboard")),
    /** Consecutive days, in the given IANA zone (else the saved one), with a completed check or review. */
    streak: (zone?: string) =>
      toResult<Streak>(client.GET("/v1/streak", { params: { query: { tz: zone } } })),
    /** The accepted study plan and its day to show now; null when no plan has been accepted. */
    currentPlan: () => toResult<CurrentPlan | null>(client.GET("/v1/plans/current")),
    /** One study plan of the learner's own, whatever its status. */
    plan: (planId: string) =>
      toResult<StudyPlan>(client.GET("/v1/plans/{plan_id}", { params: { path: { plan_id: planId } } })),
    /** Accept a proposed plan. It changes only the plan's status. */
    acceptPlan: (planId: string) =>
      toResult<StudyPlan>(
        client.POST("/v1/plans/{plan_id}/accept", {
          params: {
            path: { plan_id: planId },
            header: { "X-Synapse-CSRF": readCookie(CSRF_COOKIE) ?? "" },
          },
        }),
      ),
    /** Discard a proposed plan. It is kept, and never offered again. */
    discardPlan: (planId: string) =>
      toResult<StudyPlan>(
        client.POST("/v1/plans/{plan_id}/discard", {
          params: {
            path: { plan_id: planId },
            header: { "X-Synapse-CSRF": readCookie(CSRF_COOKIE) ?? "" },
          },
        }),
      ),
    /** What the learner may still start today; `available` is false for demo accounts and off. */
    agentAllowance: () => toResult<AgentAllowance>(client.GET("/v1/agent/allowance")),
    /** Start an agent run. The key makes a retry safe; `plan` gives a planning run its dates. */
    startAgentRun: (
      request: string,
      idempotencyKey: string,
      plan?: { due_on: string; daily_minutes: number },
    ) =>
      toResult<AgentRunStarted>(
        client.POST("/v1/agent/runs", {
          body: { request, idempotency_key: idempotencyKey, plan: plan ?? null },
          params: { header: { "X-Synapse-CSRF": readCookie(CSRF_COOKIE) ?? "" } },
        }),
      ),
    /** A run's status, route and the plan it stored, for a run the page already knows. */
    agentRun: (runId: string) =>
      toResult<AgentRunState>(
        client.GET("/v1/agent/runs/{run_id}", { params: { path: { run_id: runId } } }),
      ),
    /** Stop a run at its next step. What it spent is kept and the rest is released. */
    cancelAgentRun: (runId: string) =>
      toResult<AgentRunState>(
        client.POST("/v1/agent/runs/{run_id}/cancel", {
          params: {
            path: { run_id: runId },
            header: { "X-Synapse-CSRF": readCookie(CSRF_COOKIE) ?? "" },
          },
        }),
      ),
    /** One page of the Memory list, newest activity first; `q` searches concept names. */
    memory: (query: { q?: string; cursor?: string; limit?: number } = {}) =>
      toResult<MemoryList>(client.GET("/v1/memory", { params: { query } })),
    /** Why the learner's score on a concept is what it is. 404 when they have none. */
    conceptScore: (conceptId: string) =>
      toResult<ScoreExplanation>(
        client.GET("/v1/concepts/{concept_id}/score", {
          params: { path: { concept_id: conceptId } },
        }),
      ),
    memoryNotes: (conceptId: string) =>
      toResult<MemoryNotes>(
        client.GET("/v1/memory/concepts/{concept_id}/notes", {
          params: { path: { concept_id: conceptId } },
        }),
      ),
    /** The learner's saved provider keys: metadata only, never the key. */
    llmKeys: () =>
      toResult<LearnerKey[]>(client.GET("/v1/llm-keys")),
    /** Save the learner's key for a provider, replacing an earlier one. The key is sent once. */
    saveLlmKey: (provider: string, apiKey: string, idempotencyKey: string) =>
      toResult<LearnerKey>(
        client.PUT("/v1/llm-keys/{provider}", {
          params: {
            path: { provider: provider as "anthropic" },
            header: { "X-Synapse-CSRF": readCookie(CSRF_COOKIE) ?? "" },
          },
          body: { api_key: apiKey, idempotency_key: idempotencyKey },
        }),
      ),
    /** Delete the learner's saved key for a provider. */
    deleteLlmKey: (provider: string) =>
      toResult<unknown>(
        client.DELETE("/v1/llm-keys/{provider}", {
          params: {
            path: { provider: provider as "anthropic" },
            header: { "X-Synapse-CSRF": readCookie(CSRF_COOKIE) ?? "" },
          },
        }),
      ),
    /** Delete one memory note: the tutor no longer uses it. A repeat changes nothing. */
    deleteMemoryNote: (noteId: string) =>
      toResult<unknown>(
        client.DELETE("/v1/memory/notes/{note_id}", {
          params: {
            path: { note_id: noteId },
            header: { "X-Synapse-CSRF": readCookie(CSRF_COOKIE) ?? "" },
          },
        }),
      ),
    /** Delete every memory note on one concept, as one edit. */
    deleteMemoryNotes: (conceptId: string) =>
      toResult<NotesDeleted>(
        client.DELETE("/v1/memory/concepts/{concept_id}/notes", {
          params: {
            path: { concept_id: conceptId },
            header: { "X-Synapse-CSRF": readCookie(CSRF_COOKIE) ?? "" },
          },
        }),
      ),
    /** Ask for an archive of the learner's memory. A request while one is queued returns it. */
    startExport: () =>
      toResult<ExportStatus>(
        client.POST("/v1/exports", {
          params: {
            header: { "X-Synapse-CSRF": readCookie(CSRF_COOKIE) ?? "" },
          },
        }),
      ),
    /** The status of one archive: queued, ready, failed or expired. */
    exportStatus: (exportId: string) =>
      toResult<ExportStatus>(
        client.GET("/v1/exports/{export_id}", {
          params: { path: { export_id: exportId } },
        }),
      ),
    /**
     * "Delete memory": wipe the learning memory and keep the account. `key` makes a repeated
     * send of the same confirmation start one reset only.
     */
    resetMemory: (confirm: string, key: string) =>
      toResult<ResetStatus>(
        client.POST("/v1/memory/reset", {
          body: { confirm, idempotency_key: key },
          params: {
            header: { "X-Synapse-CSRF": readCookie(CSRF_COOKIE) ?? "" },
          },
        }),
      ),
    /** The status of one memory reset: queued, done or failed. */
    resetStatus: (resetId: string) =>
      toResult<ResetStatus>(
        client.GET("/v1/memory/reset/{reset_id}", {
          params: { path: { reset_id: resetId } },
        }),
      ),
    confirmEmail: (token: string) =>
      toResult<unknown>(
        client.POST("/v1/auth/confirm-email", { body: { token } }),
      ),
    resendConfirmation: (email: string) =>
      toResult<unknown>(
        client.POST("/v1/auth/confirm-email/resend", { body: { email } }),
      ),
    requestPasswordReset: (email: string) =>
      toResult<unknown>(
        client.POST("/v1/auth/password-reset", { body: { email } }),
      ),
    resetPassword: (token: string, newPassword: string) =>
      toResult<unknown>(
        client.POST("/v1/auth/password-reset/confirm", {
          body: { token, new_password: newPassword },
        }),
      ),
  };
}

export type WebApi = ReturnType<typeof createWebApi>;

let shared: WebApi | undefined;

/** The one client the pages use. Created on first use so tests can stub `fetch` first. */
export function api(): WebApi {
  shared ??= createWebApi();
  return shared;
}

/**
 * The download link of an archive. The API audits the download and redirects to a five-minute
 * link to the file, so the page opens this URL and does nothing else.
 */
export function exportDownloadUrl(exportId: string): string {
  return `${API_BASE_URL}/v1/exports/${exportId}/download`;
}

/** The link that starts sign-in with a provider (the browser leaves for the provider). */
export function oauthStartUrl(provider: OAuthProvider): string {
  return `${API_BASE_URL}/v1/auth/oauth/${provider}/start`;
}
