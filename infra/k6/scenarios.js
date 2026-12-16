// Load test for the latency targets of the Synapse API, run by k6 against one running stack.
//
// Four scenarios run at once: non-LLM API reads, a cached map (a topic whose concept already has a
// built map), a new map (a topic no one has built yet) and the tutor's first token. Every reply
// comes from the fixture LLM adapter, with the latency set on the stack (LLM_FIXTURE_LATENCY_MS).
//
// What is measured. k6's HTTP client reads a whole response body before it hands the response
// over, so for the two streamed endpoints (the map stream and the tutor message stream) the time
// measured is from the request to the end of the stream. That is an upper bound on the first
// event: the first map node and the first token always come no later than the end of the stream.
// The report says so next to each number. Non-LLM endpoints are plain JSON and are measured exactly.
//
// Environment (all optional except BASE_URL when the default is wrong):
//   BASE_URL   API base URL through the one origin, e.g. http://localhost:8080/api
//   DURATION   how long each scenario runs, e.g. 2m (default 2m)
//   RUN_ID     a label that makes the test accounts and topics unique per run
//   SUMMARY    where the summary JSON is written (default results/summary.json)

import http from "k6/http";
import { check, fail, sleep } from "k6";
import { Counter, Trend } from "k6/metrics";

const BASE_URL = (__ENV.BASE_URL || "http://localhost/api").replace(/\/$/, "");
const DURATION = __ENV.DURATION || "2m";
const RUN_ID = (__ENV.RUN_ID || `${Date.now()}`).toLowerCase().replace(/[^a-z0-9]/g, "");
const SUMMARY_PATH = __ENV.SUMMARY || "results/summary.json";
// Fake values: the accounts exist only for the length of one run on a throwaway stack.
const PASSWORD = "load-test-password-1";
const CSRF_COOKIE = "synapse_csrf";
const CSRF_HEADER = "x-synapse-csrf";
const JSON_HEADERS = { "Content-Type": "application/json" };
const STREAM_TIMEOUT = "180s";
const CACHED_TOPIC = "gradient descent";

// Targets, in milliseconds, read by the report and the thresholds below.
const TARGETS = {
  cached_map_stream_ms: 3000,
  new_map_submit_to_stream_end_ms: 6000,
  tutor_first_token_ms: 2000,
  api_non_llm_ms: 300,
};

const cachedMapMs = new Trend("cached_map_stream_ms", true);
const newMapMs = new Trend("new_map_submit_to_stream_end_ms", true);
const tutorMs = new Trend("tutor_first_token_ms", true);
// Per-read timings for the report's detail rows, and counts of the samples behind each target.
const apiMeMs = new Trend("api_me_ms", true);
const apiTopicsMs = new Trend("api_topics_ms", true);
const apiDashboardMs = new Trend("api_dashboard_ms", true);
const cachedSamples = new Counter("cached_map_samples");
const newMapSamples = new Counter("new_map_samples");
const tutorSamples = new Counter("tutor_samples");
const apiSamples = new Counter("api_samples");

export const options = {
  scenarios: {
    api: {
      executor: "constant-vus",
      vus: 4,
      duration: DURATION,
      exec: "apiScenario",
    },
    cached_map: {
      executor: "constant-vus",
      vus: 2,
      duration: DURATION,
      exec: "cachedMapScenario",
    },
    new_map: {
      executor: "constant-vus",
      vus: 1,
      duration: DURATION,
      exec: "newMapScenario",
    },
    tutor: {
      executor: "constant-vus",
      vus: 2,
      duration: DURATION,
      exec: "tutorScenario",
    },
  },
  thresholds: {
    cached_map_stream_ms: [`p(95)<${TARGETS.cached_map_stream_ms}`],
    new_map_submit_to_stream_end_ms: [`p(95)<${TARGETS.new_map_submit_to_stream_end_ms}`],
    tutor_first_token_ms: [`p(95)<${TARGETS.tutor_first_token_ms}`],
    "http_req_duration{kind:api}": [`p(95)<${TARGETS.api_non_llm_ms}`],
    // Every request must answer; a 4xx or 5xx anywhere fails the run.
    "http_req_failed{kind:api}": ["rate==0"],
    "http_req_failed{kind:llm}": ["rate==0"],
  },
};

// Each virtual user signs up once. k6 clears its cookie jar between iterations, so the session
// cookies are kept here and set again at the start of every iteration.
let session = null;

function csrfToken() {
  const cookies = http.cookieJar().cookiesForURL(BASE_URL);
  const values = cookies[CSRF_COOKIE] || [];
  return values.length > 0 ? values[0] : "";
}

function headersFor(method) {
  const headers = { ...JSON_HEADERS };
  if (method !== "GET") {
    headers[CSRF_HEADER] = csrfToken();
  }
  return headers;
}

function signIn(scenario) {
  // Sign-ups hash a password, and the API's database pool is small: staggering the virtual users
  // keeps their first requests from all queuing at once.
  sleep(0.5 * __VU);
  const email = `load-${RUN_ID}-${scenario}-${__VU}@example.com`;
  const body = JSON.stringify({ email, password: PASSWORD });
  const signUp = http.post(`${BASE_URL}/v1/auth/sign-up`, body, {
    headers: JSON_HEADERS,
    tags: { kind: "setup" },
  });
  if (signUp.status !== 202) {
    fail(`sign-up answered ${signUp.status}`);
  }
  const signedIn = http.post(`${BASE_URL}/v1/auth/sign-in`, body, {
    headers: JSON_HEADERS,
    tags: { kind: "setup" },
  });
  if (signedIn.status !== 200) {
    fail(`sign-in answered ${signedIn.status}`);
  }
  const cookies = http.cookieJar().cookiesForURL(BASE_URL);
  session = {
    token: cookies.synapse_session[0],
    csrf: cookies[CSRF_COOKIE][0],
  };
}

function ensureSignedIn(scenario) {
  if (session === null) {
    signIn(scenario);
    return;
  }
  const jar = http.cookieJar();
  jar.set(BASE_URL, "synapse_session", session.token);
  jar.set(BASE_URL, CSRF_COOKIE, session.csrf);
}

// A request that did not answer as expected is logged with its name and status, so a run's
// output shows which step failed.
function expectStatus(response, name, statuses) {
  if (!statuses.includes(response.status)) {
    console.warn(`${name} answered ${response.status}`);
  }
  return response;
}

function postTopic(text) {
  const response = http.post(`${BASE_URL}/v1/topics`, JSON.stringify({ text }), {
    headers: headersFor("POST"),
    tags: { kind: "llm", name: "topics" },
    timeout: STREAM_TIMEOUT,
  });
  return expectStatus(response, "topic submit", [200, 201]);
}

// Reads the map stream to its end and reports whether the map finished.
function streamMapUntilDone(topicId) {
  const response = http.get(`${BASE_URL}/v1/topics/${topicId}/map/stream`, {
    headers: { Accept: "text/event-stream" },
    tags: { kind: "llm", name: "map_stream" },
    timeout: STREAM_TIMEOUT,
  });
  expectStatus(response, "map stream", [200]);
  return response.status === 200 && response.body.includes("event: map.done");
}

// The warm-up in setup() builds the cached map once; every cached-map iteration reuses it.
export function setup() {
  const warm = { email: `load-${RUN_ID}-warm@example.com`, password: PASSWORD };
  http.post(`${BASE_URL}/v1/auth/sign-up`, JSON.stringify(warm), { headers: JSON_HEADERS });
  const signedIn = http.post(`${BASE_URL}/v1/auth/sign-in`, JSON.stringify(warm), {
    headers: JSON_HEADERS,
  });
  if (signedIn.status !== 200) {
    fail(`warm-up sign-in answered ${signedIn.status}`);
  }
  const topic = postTopic(CACHED_TOPIC).json();
  if (!topic || !topic.topic_id) {
    fail("warm-up topic was not created");
  }
  if (!streamMapUntilDone(topic.topic_id)) {
    fail("the cached map did not finish building before the run");
  }
}

export function apiScenario() {
  ensureSignedIn("api");
  const tags = { kind: "api" };
  const reads = [
    ["me", `${BASE_URL}/v1/me`, apiMeMs],
    ["topics", `${BASE_URL}/v1/topics`, apiTopicsMs],
    ["dashboard", `${BASE_URL}/v1/dashboard`, apiDashboardMs],
  ];
  for (const [name, url, trend] of reads) {
    const response = http.get(url, { tags: { ...tags, name } });
    expectStatus(response, `${name} read`, [200]);
    trend.add(response.timings.duration);
    apiSamples.add(1);
    check(response, { [`${name} answers 200`]: (r) => r.status === 200 });
  }
}

export function cachedMapScenario() {
  ensureSignedIn("cached");
  const topic = postTopic(CACHED_TOPIC).json();
  if (!topic || !topic.topic_id) {
    return;
  }
  // Timed from the stream request: the submit is not part of the first-node target for a cached map.
  const started = Date.now();
  const done = streamMapUntilDone(topic.topic_id);
  check(done, { "cached map stream ends with map.done": (ok) => ok });
  // A stream that failed is not a sample: a fast error must not count as meeting the target.
  if (done) {
    cachedMapMs.add(Date.now() - started);
    cachedSamples.add(1);
  }
}

export function newMapScenario() {
  ensureSignedIn("new");
  // A name nobody has built yet: the fixture names it as its own sense, so each one is a new map.
  const name = `Load Topic ${RUN_ID} ${__VU} ${__ITER} ${Date.now() % 100000}`;
  // Timed from the submit, so it covers the topic's own steps and the map stream.
  const started = Date.now();
  const topic = postTopic(name).json();
  if (!topic || !topic.topic_id) {
    return;
  }
  const done = streamMapUntilDone(topic.topic_id);
  check(done, { "new map stream ends with map.done": (ok) => ok });
  if (done) {
    newMapMs.add(Date.now() - started);
    newMapSamples.add(1);
  }
}

export function tutorScenario() {
  ensureSignedIn("tutor");
  const topic = postTopic(CACHED_TOPIC).json();
  if (!topic || !topic.concept_id) {
    return;
  }
  const thread = expectStatus(
    http.post(`${BASE_URL}/v1/concepts/${topic.concept_id}/thread`, null, {
      headers: headersFor("POST"),
      tags: { kind: "llm", name: "thread" },
    }),
    "thread create",
    [200, 201],
  );
  if (thread.status !== 200 && thread.status !== 201) {
    return;
  }
  const threadId = thread.json("id");
  const started = Date.now();
  const reply = http.post(
    `${BASE_URL}/v1/threads/${threadId}/messages`,
    JSON.stringify({ content: "What does the learning rate change?" }),
    {
      headers: { ...headersFor("POST"), Accept: "text/event-stream" },
      tags: { kind: "llm", name: "messages" },
      timeout: STREAM_TIMEOUT,
    },
  );
  expectStatus(reply, "tutor message", [200]);
  check(reply, {
    "tutor reply streams a first delta": (r) => r.body.includes("event: msg.delta"),
    "tutor reply ends with msg.done": (r) => r.body.includes("event: msg.done"),
  });
  // Only a reply that streamed counts toward the first-token target.
  if (reply.status === 200 && reply.body.includes("event: msg.delta")) {
    tutorMs.add(Date.now() - started);
    tutorSamples.add(1);
  }
}

// Writes the summary the report reads. k6 calls this once, at the end of the run.
export function handleSummary(data) {
  // The targets travel with the numbers, so the report compares against the same values.
  const summary = { targets: TARGETS, ...data };
  return {
    [SUMMARY_PATH]: JSON.stringify(summary, null, 2),
    stdout: `Summary written to ${SUMMARY_PATH}\n`,
  };
}
