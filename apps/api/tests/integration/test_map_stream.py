"""`GET /v1/topics/{id}/map/stream` and the new-topic start, through the real app on real
Postgres and Redis. A worker is not run: its Redis entries are written by the test."""

import dataclasses
import json
import threading
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID, uuid4

import pytest
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import InMemoryMetricReader
from redis import Redis

from synapse.graph.core.events import (
    MapDone,
    MapEdge,
    MapEvent,
    MapNode,
    MapProgress,
    fields,
    stream_key,
)
from synapse.graph.mapstream import MapStreamer
from synapse.platform.embedder import EMBEDDING_DIM
from synapse.platform.telemetry import metrics
from tests.integration.conftest import Stack
from tests.integration.isolation import Harness, User, harness_client
from tests.integration.test_identity import Api
from tests.integration.topic_fakes import RecordingAdapter, answers, install, unique

pytestmark = pytest.mark.integration


@dataclass
class FakeCelery:
    sent: list[dict[str, Any]] = field(default_factory=list)

    def send_task(self, name: str, args: list[str], queue: str, headers: dict[str, str]) -> None:
        self.sent.append({"name": name, "args": args, "queue": queue, "headers": headers})

    def close(self) -> None: ...


@pytest.fixture
def api(stack: Stack) -> Iterator[Api]:
    yield from harness_client(stack)


@pytest.fixture
def user(api: Api) -> User:
    return Harness(api).user(confirm=True)


@pytest.fixture
def celery(api: Api) -> FakeCelery:
    fake = FakeCelery()
    api.client.app.state.celery = fake  # type: ignore[attr-defined]
    return fake


@pytest.fixture
def redis(stack: Stack) -> Iterator[Redis]:
    client = Redis.from_url(stack.redis_url)
    yield client
    client.close()


@pytest.fixture
def reader() -> Iterator[InMemoryMetricReader]:
    saved = (
        metrics._provider,
        metrics._state,
        metrics._spend,
        metrics._topic_resolve,
        metrics._first_node,
    )
    memory = InMemoryMetricReader()
    metrics.install(MeterProvider(metric_readers=[memory]))
    try:
        yield memory
    finally:
        (
            metrics._provider,
            metrics._state,
            metrics._spend,
            metrics._topic_resolve,
            metrics._first_node,
        ) = saved


def first_node_count(reader: InMemoryMetricReader) -> int:
    data = reader.get_metrics_data()
    for resource in data.resource_metrics if data else []:
        for scope in resource.scope_metrics:
            for metric in scope.metrics:
                if metric.name == metrics.MAP_FIRST_NODE_DURATION:
                    return sum(int(getattr(p, "count", 0)) for p in metric.data.data_points)
    return 0


def new_topic(api: Api, user: User, name: str) -> dict[str, Any]:
    adapter = install(api.client.app, answers(name))  # type: ignore[arg-type]
    response = api.client.post("/v1/topics", json={"text": name}, headers=user.headers())
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    body["adapter"] = adapter
    return body


def build_of(api: Api, concept_id: str) -> UUID:
    (row,) = api.owner(
        "SELECT id FROM map_builds WHERE topic_concept_id = :c AND status = 'running'",
        c=UUID(concept_id),
    )
    return row[0]  # type: ignore[no-any-return]


def sse(api: Api, user: User, topic_id: str, last_id: str | None = None) -> tuple[str, Any]:
    headers = user.headers() | ({"Last-Event-ID": last_id} if last_id is not None else {})
    with api.client.stream("GET", f"/v1/topics/{topic_id}/map/stream", headers=headers) as r:
        body = "".join(r.iter_text())
        return body, r


def events(body: str) -> list[dict[str, Any]]:
    """The event frames of a body: id (or None), event name and parsed data."""
    found = []
    for block in body.split("\n\n"):
        lines = dict(line.split(": ", 1) for line in block.splitlines() if not line.startswith(":"))
        if "event" in lines:
            found.append(
                {"id": lines.get("id"), "event": lines["event"], "data": json.loads(lines["data"])}
            )
    return found


def put(redis: Redis, build_id: UUID, *entries: tuple[str, MapEvent]) -> None:
    for entry_id, event in entries:
        redis.xadd(stream_key(build_id), fields(event), id=entry_id)  # type: ignore[arg-type]


def node(name: str, depth: int = 0) -> MapNode:
    return MapNode(ref=name.lower(), name=name, description=f"About {name}", depth=depth)


def done(nodes: int = 2, edges: int = 1) -> MapDone:
    return MapDone(base_map_id=uuid4(), nodes=nodes, edges=edges, dropped_edges=[])


def vector() -> str:
    return "[" + ",".join(["1"] + ["0"] * (EMBEDDING_DIM - 1)) + "]"


def concept_row(api: Api, name: str) -> UUID:
    """A concept written by hand (as the owner role), so a map can exist before a topic is typed."""
    concept_id = uuid4()
    api.owner(
        "INSERT INTO concepts (id, name, description, embedding, created_at)"
        " VALUES (:id, :name, :desc, CAST(:v AS vector), now())",
        id=concept_id,
        name=name,
        desc=f"About {name}",
        v=vector(),
    )
    return concept_id


def base_map(api: Api, root: UUID, root_name: str, prereq: str) -> UUID:
    """A committed base map: the root and one prerequisite, with the edge between them."""
    other, map_id = concept_row(api, prereq), uuid4()
    api.owner(
        "INSERT INTO base_maps (id, root_concept_id, prompt_id, model, policy_version, created_at)"
        " VALUES (:m, :r, 'map_prerequisites@v1', 'fixture', 'policy-1', now())",
        m=map_id,
        r=root,
    )
    for concept, depth, position in ((root, 0, 0), (other, 1, 1)):
        api.owner(
            "INSERT INTO base_map_nodes (base_map_id, concept_id, depth, position)"
            " VALUES (:m, :c, :d, :p)",
            m=map_id,
            c=concept,
            d=depth,
            p=position,
        )
    api.owner(
        "INSERT INTO edges (id, src_id, dst_id, type, created_at)"
        " VALUES (:id, :s, :d, 'prerequisite_of', now())",
        id=uuid4(),
        s=other,
        d=root,
    )
    return map_id


def end_build(api: Api, build_id: UUID, *, status: str, base_map_id: UUID | None = None) -> None:
    api.owner(
        "UPDATE map_builds SET status = :s, base_map_id = :b, ended_at = now(),"
        " error_code = CASE WHEN :s = 'failed' THEN 'lease_expired' END WHERE id = :id",
        s=status,
        b=base_map_id,
        id=build_id,
    )


_TIMERS: list[threading.Timer] = []


def later(seconds: float, call: Callable[[], None]) -> threading.Timer:
    timer = threading.Timer(seconds, call)
    _TIMERS.append(timer)
    timer.start()
    return timer


@pytest.fixture(autouse=True)
def stop_timers() -> Iterator[None]:
    """A test that fails early must not leave a timer writing after it ended."""
    yield
    while _TIMERS:
        timer = _TIMERS.pop()
        timer.cancel()
        timer.join()


def quick_pings(api: Api, seconds: float = 0.1) -> None:
    app: Any = api.client.app
    app.state.map_streamer = MapStreamer(app.state.database, app.state.redis, ping_seconds=seconds)


# --- starting the build from the new-topic flow -------------------------------------------------


def test_matrix_a_new_topic_starts_one_build_and_sends_one_message(
    api: Api, user: User, celery: FakeCelery
) -> None:
    name = unique("Entropy")
    first = new_topic(api, user, name)
    assert first["status"] == "resolved" and first["map_status"] == "started"
    build_id = build_of(api, first["concept_id"])
    assert [(m["name"], m["args"], m["queue"]) for m in celery.sent] == [
        ("synapse.map.build", [str(build_id)], "map")
    ]
    assert celery.sent[0]["headers"].get("traceparent")

    # The same topic again (another user's, or this user's) joins the build: no row, no message.
    second = api.client.post("/v1/topics", json={"text": name}, headers=user.headers()).json()
    assert second["map_status"] == "attached" and second["concept_id"] == first["concept_id"]
    assert len(celery.sent) == 1
    rows = api.owner(
        "SELECT id FROM map_builds WHERE topic_concept_id = :c", c=UUID(first["concept_id"])
    )
    assert len(rows) == 1


def test_matrix_a_topic_with_a_map_starts_nothing(api: Api, user: User, celery: FakeCelery) -> None:
    name = unique("Cached")
    root = concept_row(api, name)
    base_map(api, root, name, unique("Prereq"))
    body = new_topic(api, user, name)
    assert body["map_status"] == "cached" and body["concept_id"] == str(root)
    assert celery.sent == []
    assert api.owner("SELECT id FROM map_builds WHERE topic_concept_id = :c", c=root) == []


def test_a_sense_choice_starts_the_build_too(api: Api, user: User, celery: FakeCelery) -> None:
    a, b = unique("Mercury (planet)"), unique("Mercury (element)")
    install(api.client.app, answers(a, b))  # type: ignore[arg-type]
    topic = api.client.post("/v1/topics", json={"text": "mercury"}, headers=user.headers()).json()
    assert topic["map_status"] is None and celery.sent == []  # nothing to build yet
    picked = api.client.post(
        f"/v1/topics/{topic['topic_id']}/sense", json={"index": 0}, headers=user.headers()
    ).json()
    assert picked["map_status"] == "started"
    assert [m["args"] for m in celery.sent] == [[str(build_of(api, picked["concept_id"]))]]


def test_a_message_that_cannot_be_sent_leaves_the_row_for_the_sweeper(api: Api, user: User) -> None:
    class Down(FakeCelery):
        def send_task(self, *args: Any, **kwargs: Any) -> None:
            raise OSError("broker down")

    api.client.app.state.celery = Down()  # type: ignore[attr-defined]
    body = new_topic(api, user, unique("Offline"))
    assert body["map_status"] == "started"  # the request still succeeds
    assert build_of(api, body["concept_id"])


# --- the stream ---------------------------------------------------------------------------------


def test_matrix_live_build_streams_entries_in_order_with_their_ids(
    api: Api, user: User, celery: FakeCelery, redis: Redis, reader: InMemoryMetricReader
) -> None:
    topic = new_topic(api, user, unique("Live"))
    build_id = build_of(api, topic["concept_id"])
    put(
        redis,
        build_id,
        ("1-0", node("Root")),
        ("2-0", node("Prereq", 1)),
        ("3-0", MapEdge(src="prereq", dst="root")),
        ("4-0", MapProgress(nodes=2, edges=1)),
        ("5-0", done()),
    )
    body, response = sse(api, user, topic["topic_id"])
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    assert response.headers["cache-control"] == "no-cache, no-transform"
    assert body.startswith(": connected\n\n")  # the first bytes, before anything is looked up
    got = events(body)
    assert [(e["id"], e["event"]) for e in got] == [
        ("1-0", "map.node"),
        ("2-0", "map.node"),
        ("3-0", "map.edge"),
        ("4-0", "map.progress"),
        ("5-0", "map.done"),
    ]
    assert all(e["data"]["v"] == 1 for e in got)
    assert first_node_count(reader) == 1
    redis.delete(stream_key(build_id))


def test_matrix_resume_with_last_event_id_has_no_duplicates(
    api: Api, user: User, celery: FakeCelery, redis: Redis
) -> None:
    topic = new_topic(api, user, unique("Resume"))
    build_id = build_of(api, topic["concept_id"])
    put(redis, build_id, ("1-0", node("Root")), ("2-0", node("Prereq", 1)))
    put(redis, build_id, ("3-0", MapEdge(src="prereq", dst="root")), ("4-0", done()))
    resumed, _ = sse(api, user, topic["topic_id"], last_id="2-0")
    assert [e["id"] for e in events(resumed)] == ["3-0", "4-0"]
    # Whatever a first connection delivered plus the resume is each entry exactly once.
    first_part = ["1-0", "2-0"]
    seen = first_part + [e["id"] for e in events(resumed)]
    assert seen == ["1-0", "2-0", "3-0", "4-0"]
    # Not an entry id: ignored, so the stream starts from the beginning.
    odd, _ = sse(api, user, topic["topic_id"], last_id="not-an-id")
    assert [e["id"] for e in events(odd)] == ["1-0", "2-0", "3-0", "4-0"]
    redis.delete(stream_key(build_id))


def test_a_quiet_build_is_pinged_until_its_last_event(
    api: Api, user: User, celery: FakeCelery, redis: Redis
) -> None:
    quick_pings(api, 0.1)
    topic = new_topic(api, user, unique("Quiet"))
    build_id = build_of(api, topic["concept_id"])
    timer = later(0.6, lambda: put(redis, build_id, ("1-0", node("Root")), ("2-0", done())))
    body, _ = sse(api, user, topic["topic_id"])
    timer.join()
    assert body.count(": ping\n\n") >= 2
    assert [e["event"] for e in events(body)] == ["map.node", "map.done"]
    redis.delete(stream_key(build_id))


def test_matrix_cached_map_comes_from_postgres_with_no_llm_call(
    api: Api, user: User, celery: FakeCelery, reader: InMemoryMetricReader
) -> None:
    name = unique("Cached stream")
    root = concept_row(api, name)
    map_id = base_map(api, root, name, unique("Its prerequisite"))
    topic = new_topic(api, user, name)
    adapter: RecordingAdapter = topic["adapter"]
    body, _ = sse(api, user, topic["topic_id"])
    got = events(body)
    assert [e["event"] for e in got] == [
        "map.node",
        "map.node",
        "map.edge",
        "map.states",
        "map.path",
        "map.done",
    ]
    assert all(e["id"] is None for e in got)  # a snapshot has no stream entry ids
    assert got[0]["data"]["name"] == name and got[0]["data"]["depth"] == 0
    assert got[1]["data"]["depth"] == 1
    assert (got[2]["data"]["src"], got[2]["data"]["dst"]) == (
        got[1]["data"]["ref"],
        got[0]["data"]["ref"],
    )
    assert got[-1]["data"]["base_map_id"] == str(map_id)
    assert (got[-1]["data"]["nodes"], got[-1]["data"]["edges"]) == (2, 1)
    assert "map_prerequisites@v1" not in adapter.asked and celery.sent == []
    assert first_node_count(reader) == 1


def test_matrix_expired_stream_sends_reset_then_a_snapshot(
    api: Api, user: User, celery: FakeCelery
) -> None:
    name = unique("Expired")
    root = concept_row(api, name)
    map_id = base_map(api, root, name, unique("Gone prerequisite"))
    topic = new_topic(api, user, name)
    body, _ = sse(api, user, topic["topic_id"], last_id="7-3")  # the build's stream is gone
    got = events(body)
    assert [e["event"] for e in got] == [
        "map.reset",
        "map.node",
        "map.node",
        "map.edge",
        "map.states",
        "map.path",
        "map.done",
    ]
    assert got[-1]["data"]["base_map_id"] == str(map_id)


def test_a_finished_build_whose_stream_still_exists_resumes_from_it(
    api: Api, user: User, celery: FakeCelery, redis: Redis
) -> None:
    topic = new_topic(api, user, unique("Finished"))
    build_id = build_of(api, topic["concept_id"])
    root = UUID(topic["concept_id"])
    map_id = base_map(api, root, "x", unique("Finished prerequisite"))
    end_build(api, build_id, status="done", base_map_id=map_id)
    put(redis, build_id, ("1-0", node("Root")), ("2-0", node("Prereq", 1)), ("3-0", done()))
    resumed, _ = sse(api, user, topic["topic_id"], last_id="1-0")
    assert [(e["id"], e["event"]) for e in events(resumed)] == [
        ("2-0", "map.node"),
        ("3-0", "map.done"),
    ]
    fresh, _ = sse(api, user, topic["topic_id"])  # no header: straight from Postgres
    assert [e["event"] for e in events(fresh)][-1] == "map.done"
    assert all(e["id"] is None for e in events(fresh))
    redis.delete(stream_key(build_id))


def test_a_live_build_sends_the_personal_view_just_before_map_done(
    api: Api, user: User, celery: FakeCelery, redis: Redis
) -> None:
    topic = new_topic(api, user, unique("Personal live"))
    build_id = build_of(api, topic["concept_id"])
    map_id = base_map(api, UUID(topic["concept_id"]), "x", unique("Personal live prerequisite"))
    end_build(api, build_id, status="done", base_map_id=map_id)
    finished = MapDone(base_map_id=map_id, nodes=2, edges=1, dropped_edges=[])
    put(redis, build_id, ("1-0", node("Root")), ("2-0", node("Prereq", 1)), ("3-0", finished))
    body, _ = sse(api, user, topic["topic_id"], last_id="1-0")
    got = events(body)
    assert [(e["id"], e["event"]) for e in got] == [
        ("2-0", "map.node"),
        (None, "map.states"),
        (None, "map.path"),
        ("3-0", "map.done"),
    ]
    assert len(got[1]["data"]["nodes"]) == 2
    assert len(got[2]["data"]["order"]) == 1  # the one prerequisite, root excluded
    redis.delete(stream_key(build_id))


def test_matrix_a_lost_end_event_is_replaced_from_the_build_row(
    api: Api, user: User, celery: FakeCelery, redis: Redis
) -> None:
    quick_pings(api, 0.1)
    topic = new_topic(api, user, unique("Lost end"))
    build_id = build_of(api, topic["concept_id"])
    map_id = base_map(api, UUID(topic["concept_id"]), "x", unique("Lost prerequisite"))
    put(redis, build_id, ("1-0", node("Root")))  # the worker died before `map.done` reached Redis
    timer = later(0.5, lambda: end_build(api, build_id, status="done", base_map_id=map_id))
    body, _ = sse(api, user, topic["topic_id"])
    timer.join()
    assert [e["event"] for e in events(body)] == [
        "map.node",
        "map.reset",
        "map.node",
        "map.node",
        "map.edge",
        "map.states",
        "map.path",
        "map.done",
    ]
    redis.delete(stream_key(build_id))


def test_a_lost_failure_event_is_replaced_from_the_build_row(
    api: Api, user: User, celery: FakeCelery
) -> None:
    quick_pings(api, 0.1)
    topic = new_topic(api, user, unique("Lost failure"))
    build_id = build_of(api, topic["concept_id"])
    timer = later(0.4, lambda: end_build(api, build_id, status="failed"))
    body, _ = sse(api, user, topic["topic_id"])
    timer.join()
    (failed,) = events(body)
    assert (failed["event"], failed["data"]["code"]) == ("map.failed", "lease_expired")


def test_matrix_a_failed_build_and_a_topic_without_one_say_so(
    api: Api, user: User, celery: FakeCelery
) -> None:
    topic = new_topic(api, user, unique("Failed"))
    build_id = build_of(api, topic["concept_id"])
    end_build(api, build_id, status="failed")
    (failed,) = events(sse(api, user, topic["topic_id"])[0])
    assert (failed["event"], failed["data"]["code"]) == ("map.failed", "lease_expired")

    api.owner("DELETE FROM map_builds WHERE id = :id", id=build_id)
    (none,) = events(sse(api, user, topic["topic_id"])[0])
    assert (none["event"], none["data"]["code"]) == ("map.failed", "not_started")


def test_matrix_user_b_gets_404_for_user_as_topic(api: Api, user: User, celery: FakeCelery) -> None:
    topic = new_topic(api, user, unique("Private"))
    other = Harness(api).user(confirm=True)
    response = api.client.get(f"/v1/topics/{topic['topic_id']}/map/stream", headers=other.headers())
    assert (response.status_code, response.json()["code"]) == (404, "not_found")
    missing = api.client.get(f"/v1/topics/{uuid4()}/map/stream", headers=user.headers())
    assert missing.status_code == 404


def test_matrix_a_topic_waiting_for_a_meaning_has_no_stream(api: Api, user: User) -> None:
    install(api.client.app, answers(unique("A"), unique("B")))  # type: ignore[arg-type]
    topic = api.client.post("/v1/topics", json={"text": "thing"}, headers=user.headers()).json()
    response = api.client.get(f"/v1/topics/{topic['topic_id']}/map/stream", headers=user.headers())
    assert (response.status_code, response.json()["code"]) == (409, "topic_not_resolved")


def test_a_snapshot_has_only_prerequisite_edges_among_the_maps_own_nodes(
    api: Api, user: User, celery: FakeCelery
) -> None:
    name = unique("Edge filter")
    root = concept_row(api, name)
    map_id = base_map(api, root, name, unique("Edge filter prerequisite"))
    outside = concept_row(api, unique("Not on the map"))
    (on_map,) = api.owner(
        "SELECT concept_id FROM base_map_nodes WHERE base_map_id = :m AND depth = 1", m=map_id
    )
    for src, dst, kind in (
        (outside, root, "prerequisite_of"),  # leaves the map: an end is not a node of it
        (root, outside, "prerequisite_of"),
        (root, on_map[0], "similar_to"),  # both ends on the map, but not a prerequisite
    ):
        api.owner(
            "INSERT INTO edges (id, src_id, dst_id, type, created_at)"
            " VALUES (:id, :s, :d, :t, now())",
            id=uuid4(),
            s=src,
            d=dst,
            t=kind,
        )
    topic = new_topic(api, user, name)
    got = events(sse(api, user, topic["topic_id"])[0])
    assert [e["event"] for e in got].count("map.edge") == 1
    assert got[-1]["data"]["edges"] == 1


def test_a_finished_build_whose_stream_expired_sends_a_reset_without_waiting(
    api: Api, user: User, celery: FakeCelery
) -> None:
    quick_pings(api, 30)  # a wait on the vanished stream would last one ping, far past the test
    topic = new_topic(api, user, unique("Expired build"))
    build_id = build_of(api, topic["concept_id"])
    map_id = base_map(api, UUID(topic["concept_id"]), "x", unique("Expired build prerequisite"))
    end_build(api, build_id, status="done", base_map_id=map_id)  # and no Redis stream at all
    body, _ = sse(api, user, topic["topic_id"], last_id="1-0")
    got = events(body)
    assert got[0]["event"] == "map.reset"
    assert got[-1]["event"] == "map.done" and ": ping" not in body


def test_an_entry_that_does_not_parse_is_skipped_and_the_stream_goes_on(
    api: Api, user: User, celery: FakeCelery, redis: Redis
) -> None:
    quick_pings(api, 0.1)
    topic = new_topic(api, user, unique("Poisoned"))
    build_id = build_of(api, topic["concept_id"])
    put(redis, build_id, ("1-0", node("Root")))
    redis.xadd(stream_key(build_id), {"type": "map.node", "data": "not json"}, id="2-0")
    timer = later(0.4, lambda: put(redis, build_id, ("3-0", done())))
    body, _ = sse(api, user, topic["topic_id"])
    timer.join()
    assert [(e["id"], e["event"]) for e in events(body)] == [
        ("1-0", "map.node"),
        ("3-0", "map.done"),
    ]
    assert body.count(": ping") <= 6  # pings arrive on the interval, not in a busy loop
    redis.delete(stream_key(build_id))


@pytest.fixture
def hosted(stack: Stack) -> Iterator[Api]:
    yield from harness_client(stack, feature_budgets="true")


def _topics_of(api: Api, user: User) -> int:
    (row,) = api.owner("SELECT count(*) FROM user_topics WHERE user_id = :u", u=user.id)
    return int(row[0])


@pytest.mark.parametrize(
    ("change", "status", "code"),
    [
        ({"new_maps_per_day": 0}, 429, "map_allowance_exceeded"),
        ({"breaker_daily_micro_usd": 0}, 503, "breaker_open"),
    ],
)
def test_a_new_topic_the_budget_refuses_is_not_stored(
    hosted: Api, change: dict[str, int], status: int, code: str
) -> None:
    app: Any = hosted.client.app
    app.state.budget_config = dataclasses.replace(app.state.budget_config, **change)
    app.state.celery = celery = FakeCelery()
    user = Harness(hosted).user(confirm=True)

    name = unique("Refused")
    install(app, answers(name))
    response = hosted.client.post("/v1/topics", json={"text": name}, headers=user.headers())
    assert (response.status_code, response.json()["code"]) == (status, code)
    assert _topics_of(hosted, user) == 0 and celery.sent == []

    a, b = unique("Refused (one)"), unique("Refused (two)")
    install(app, answers(a, b))
    waiting = hosted.client.post("/v1/topics", json={"text": "refused"}, headers=user.headers())
    assert waiting.status_code == 200 and waiting.json()["map_status"] is None
    picked = hosted.client.post(
        f"/v1/topics/{waiting.json()['topic_id']}/sense", json={"index": 0}, headers=user.headers()
    )
    assert (picked.status_code, picked.json()["code"]) == (status, code)
    assert celery.sent == []
    assert hosted.owner("SELECT id FROM map_builds WHERE status = 'running'") == []


def test_the_stream_needs_a_session(api: Api) -> None:
    response = api.client.get(f"/v1/topics/{uuid4()}/map/stream")
    assert (response.status_code, response.json()["code"]) == (401, "not_authenticated")
