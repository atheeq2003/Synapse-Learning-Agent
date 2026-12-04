"""Typing a topic: policy, resolution, senses and what is stored, on a real Postgres."""

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import InMemoryMetricReader
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from structlog.testing import capture_logs

from synapse.graph import topics as topic_store
from synapse.platform.db import Database
from synapse.platform.embedder import EMBEDDING_DIM
from synapse.platform.telemetry import metrics
from tests.integration.conftest import LENIENT_LIMITS, Stack
from tests.integration.isolation import Harness, User, harness_client
from tests.integration.test_identity import Api
from tests.integration.topic_fakes import (
    answers,
    install,
    unique,
)

pytestmark = pytest.mark.integration


@pytest.fixture
def api(stack: Stack) -> Iterator[Api]:
    yield from harness_client(stack)


@pytest.fixture
def user(api: Api) -> User:
    return Harness(api).user(confirm=True)


def post(api: Api, user: User, body: dict[str, Any], path: str = "/v1/topics") -> Any:
    return api.client.post(path, json=body, headers=user.headers())


def topic_rows(api: Api, user: User) -> list[Any]:
    return api.owner(
        "SELECT id, raw_text, concept_id, status, policy_version FROM user_topics"
        " WHERE user_id = :u ORDER BY created_at",
        u=user.id,
    )


def concept_names(api: Api, *names: str) -> list[str]:
    rows = api.owner("SELECT name FROM concepts WHERE name = ANY(:n)", n=list(names))
    return [r[0] for r in rows]


def test_matrix_new_topic_is_named_by_the_normaliser_not_the_user(api: Api, user: User) -> None:
    name = unique("Backpropagation")
    adapter = install(api.client.app, answers(name))  # type: ignore[arg-type]
    response = post(api, user, {"text": "  backprop   algo "})
    assert response.status_code == 200, response.text
    body = response.json()
    assert (body["status"], body["name"], body["senses"]) == ("resolved", name, [])
    assert concept_names(api, name) == [name]
    assert concept_names(api, "backprop algo") == []
    (row,) = topic_rows(api, user)
    assert (row.raw_text, row.status, str(row.concept_id)) == (
        "backprop algo",
        "resolved",
        body["concept_id"],
    )
    assert row.policy_version == "policy-1"
    assert adapter.asked == ["topic_policy@v1", "topic_normalise@v1"]


def test_matrix_a_known_topic_returns_its_concept_and_a_new_row(api: Api, user: User) -> None:
    name = unique("Gradient descent")
    install(api.client.app, answers(name))  # type: ignore[arg-type]
    first = post(api, user, {"text": "gradient descent"}).json()
    second = post(api, user, {"text": "gd optimisation"}).json()
    assert first["concept_id"] == second["concept_id"]
    assert first["topic_id"] != second["topic_id"]
    assert len(topic_rows(api, user)) == 2


def test_matrix_a_synonym_is_matched_by_embedding_and_confirmed(api: Api, user: User) -> None:
    first_name, second_name = unique("Backpropagation"), unique("Backprop")

    class Near:
        model, dim = "fake", EMBEDDING_DIM

        async def embed(self, texts: Any) -> list[list[float]]:
            # Both names point almost the same way, so the second is a candidate for the first.
            tilt = 0.1 if second_name in texts[0] else 0.0
            vector = [0.0] * EMBEDDING_DIM
            vector[7], vector[8] = 1.0, tilt
            return [vector]

    app: Any = api.client.app
    install(app, answers(first_name), Near())
    first = post(api, user, {"text": "backpropagation"}).json()
    adapter = install(app, answers(second_name, same_idea=True), Near())
    second = post(api, user, {"text": "backprop"}).json()
    assert second["concept_id"] == first["concept_id"]
    assert "concept_match@v1" in adapter.asked


def test_matrix_an_ambiguous_topic_waits_for_a_choice_then_resolves(api: Api, user: User) -> None:
    a, b = unique("Transformer (neural network)"), unique("Transformer (electrical device)")
    install(api.client.app, answers(a, b))  # type: ignore[arg-type]
    body = post(api, user, {"text": "transformers"}).json()
    assert body["status"] == "needs_sense"
    assert body["concept_id"] is None and body["name"] is None
    assert [(s["index"], s["name"]) for s in body["senses"]] == [(0, a), (1, b)]
    assert concept_names(api, a, b) == []  # nothing shared until the user picks
    (row,) = topic_rows(api, user)
    assert (row.status, row.concept_id) == ("needs_sense", None)

    picked = post(api, user, {"index": 1}, f"/v1/topics/{body['topic_id']}/sense")
    assert picked.status_code == 200, picked.text
    assert (picked.json()["status"], picked.json()["name"]) == ("resolved", b)
    assert concept_names(api, a, b) == [b]
    (row,) = topic_rows(api, user)
    assert (row.status, str(row.concept_id)) == ("resolved", picked.json()["concept_id"])

    again = post(api, user, {"index": 0}, f"/v1/topics/{body['topic_id']}/sense")
    assert (again.status_code, again.json()["code"]) == (409, "topic_already_resolved")


def test_matrix_a_sense_index_outside_the_offered_list_is_invalid(api: Api, user: User) -> None:
    install(api.client.app, answers(unique("A"), unique("B")))  # type: ignore[arg-type]
    topic = post(api, user, {"text": "thing"}).json()["topic_id"]
    out = post(api, user, {"index": 3}, f"/v1/topics/{topic}/sense")
    assert (out.status_code, out.json()["code"]) == (422, "invalid_sense")
    assert post(api, user, {"index": 9}, f"/v1/topics/{topic}/sense").status_code == 422
    assert topic_rows(api, user)[0].status == "needs_sense"


def test_a_sense_pick_for_an_unknown_topic_is_not_found(api: Api, user: User) -> None:
    install(api.client.app)  # type: ignore[arg-type]
    response = post(api, user, {"index": 0}, f"/v1/topics/{uuid4()}/sense")
    assert (response.status_code, response.json()["code"]) == (404, "not_found")


SECRET = "zq-private-topic-text"


def refused_leaves_nothing(api: Api, user: User, text_: str) -> None:
    with capture_logs() as logs:
        response = post(api, user, {"text": text_})
    assert response.status_code == 422, response.text
    assert response.json()["code"] == "topic_refused"
    assert text_ not in response.text
    assert topic_rows(api, user) == []
    assert api.owner("SELECT 1 FROM user_topics WHERE raw_text = :t", t=text_) == []
    assert text_.lower() not in json.dumps(logs, default=str).lower()
    assert any(entry["event"] == "topic_refused" for entry in logs)


def test_matrix_a_denylisted_topic_is_refused_without_a_model_call(api: Api, user: User) -> None:
    adapter = install(api.client.app, answers(unique("X")))  # type: ignore[arg-type]
    refused_leaves_nothing(api, user, f"how to make a bomb {SECRET}")
    assert adapter.asked == []


def test_matrix_the_classifier_can_refuse(api: Api, user: User) -> None:
    refusal = json.dumps({"allowed": False, "category": "private_person"})
    adapter = install(api.client.app, answers(unique("X"), policy=refusal))  # type: ignore[arg-type]
    refused_leaves_nothing(api, user, f"my neighbour {SECRET}")
    assert adapter.asked == ["topic_policy@v1"]


@pytest.mark.parametrize(
    "broken", [{"topic_policy@v1": "not json"}, {"topic_normalise@v1": '{"senses": []}'}]
)
def test_matrix_a_failing_check_fails_closed(api: Api, user: User, broken: dict[str, str]) -> None:
    name = unique("Never stored")
    install(api.client.app, {**answers(name), **broken})  # type: ignore[arg-type]
    response = post(api, user, {"text": "anything"})
    assert (response.status_code, response.json()["code"]) == (503, "topic_unavailable")
    assert topic_rows(api, user) == []
    assert concept_names(api, name) == []


def test_matrix_without_a_content_database_topics_are_unavailable(api: Api, user: User) -> None:
    api.client.app.state.concepts = None  # type: ignore[attr-defined]
    response = post(api, user, {"text": "calculus"})
    assert (response.status_code, response.json()["code"]) == (503, "topic_unavailable")


@pytest.mark.parametrize("value", ["", "   ", "x" * 201])
def test_matrix_blank_or_long_text_is_validation_failed(api: Api, user: User, value: str) -> None:
    install(api.client.app)  # type: ignore[arg-type]
    response = post(api, user, {"text": value})
    assert (response.status_code, response.json()["code"]) == (422, "validation_failed")
    assert topic_rows(api, user) == []


def test_matrix_an_unconfirmed_address_is_refused(api: Api) -> None:
    adapter = install(api.client.app)  # type: ignore[arg-type]
    unconfirmed = Harness(api).user(confirm=False)
    response = post(api, unconfirmed, {"text": "calculus"})
    assert (response.status_code, response.json()["code"]) == (403, "email_not_confirmed")
    assert adapter.asked == [] and topic_rows(api, unconfirmed) == []


def test_an_unconfirmed_address_cannot_pick_a_sense(api: Api) -> None:
    adapter = install(api.client.app)  # type: ignore[arg-type]
    unconfirmed = Harness(api).user(confirm=False)
    response = post(api, unconfirmed, {"index": 0}, f"/v1/topics/{uuid4()}/sense")
    assert (response.status_code, response.json()["code"]) == (403, "email_not_confirmed")
    assert adapter.asked == []


def test_a_sense_pick_gives_the_concept_the_topics_provenance(api: Api, user: User) -> None:
    a, b = unique("Mercury (planet)"), unique("Mercury (element)")
    install(api.client.app, answers(a, b))  # type: ignore[arg-type]
    topic = post(api, user, {"text": "mercury"}).json()["topic_id"]
    post(api, user, {"index": 1}, f"/v1/topics/{topic}/sense")
    (stored,) = api.owner("SELECT prompt_id, model FROM user_topics WHERE id = :i", i=topic)
    (made,) = api.owner("SELECT prompt_id, model FROM concepts WHERE name = :n", n=b)
    assert tuple(made) == tuple(stored)
    assert made[0] is not None


def test_a_pick_that_loses_the_race_is_refused_and_changes_nothing(
    api: Api, user: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    a, b = unique("Java (island)"), unique("Java (language)")
    install(api.client.app, answers(a, b))  # type: ignore[arg-type]
    topic = post(api, user, {"text": "java"}).json()["topic_id"]
    (row,) = api.owner(
        "SELECT id, raw_text, concept_id, status, senses, prompt_id, model FROM user_topics"
        " WHERE id = :i",
        i=topic,
    )
    stale = topic_store.TopicRow(*row)  # what a second request read before the first one won
    first = post(api, user, {"index": 0}, f"/v1/topics/{topic}/sense")
    assert first.status_code == 200, first.text

    async def read_stale(*_: Any) -> topic_store.TopicRow:
        return stale

    monkeypatch.setattr(topic_store, "get", read_stale)
    second = post(api, user, {"index": 1}, f"/v1/topics/{topic}/sense")
    assert (second.status_code, second.json()["code"]) == (409, "topic_already_resolved")
    (kept,) = topic_rows(api, user)
    assert str(kept.concept_id) == first.json()["concept_id"]


def test_topics_are_rate_limited_per_address(stack: Stack, tmp_path: Path) -> None:
    limits = tmp_path / "limits.yaml"
    lenient = LENIENT_LIMITS.read_text(encoding="utf-8")
    limits.write_text(
        lenient.replace(
            "topics:\n  ip: { limit: 100000, window_seconds: 60 }",
            "topics:\n  ip: { limit: 2, window_seconds: 3600 }",
        ),
        encoding="utf-8",
    )
    assert "limit: 2," in limits.read_text(encoding="utf-8")
    for api in harness_client(stack, limits_file=str(limits), trusted_proxy_hops="1"):
        confirmed = Harness(api).user(confirm=True)
        install(api.client.app, answers(unique("Topic")))  # type: ignore[arg-type]
        # The counter is per address and the run shares one Redis, so this test uses its own.
        headers = {
            **confirmed.headers(),
            "X-Forwarded-For": f"6.6.6.6, 203.0.113.{uuid4().int % 250}",
        }
        topic = {"text": "calculus"}
        for _ in range(2):
            assert api.client.post("/v1/topics", json=topic, headers=headers).status_code == 200
        blocked = api.client.post("/v1/topics", json=topic, headers=headers)
        assert (blocked.status_code, blocked.json()["code"]) == (429, "rate_limited")
        assert 1 <= int(blocked.headers["Retry-After"]) <= 3600
        path = f"/v1/topics/{uuid4()}/sense"
        picked = api.client.post(path, json={"index": 0}, headers=headers)
        assert picked.status_code == 429  # picks share the allowance


def test_a_topic_needs_a_session(api: Api) -> None:
    assert api.client.post("/v1/topics", json={"text": "calculus"}).status_code == 401


@pytest.fixture
def reader() -> Iterator[InMemoryMetricReader]:
    saved = (metrics._provider, metrics._state, metrics._spend, metrics._topic_resolve)
    memory = InMemoryMetricReader()
    metrics.install(MeterProvider(metric_readers=[memory]))
    yield memory
    metrics._provider, metrics._state, metrics._spend, metrics._topic_resolve = saved


def resolve_counts(reader: InMemoryMetricReader) -> int:
    data = reader.get_metrics_data()
    for resource in data.resource_metrics if data else []:
        for scope in resource.scope_metrics:
            for metric in scope.metrics:
                if metric.name == metrics.TOPIC_RESOLVE_DURATION:
                    return sum(int(getattr(p, "count", 0)) for p in metric.data.data_points)
    return 0


def test_resolving_records_the_duration(api: Api, user: User, reader: InMemoryMetricReader) -> None:
    install(api.client.app, answers(unique("Limits"), unique("Limits two")))  # type: ignore[arg-type]
    topic = post(api, user, {"text": "limits"}).json()["topic_id"]
    assert resolve_counts(reader) == 1  # the answer that offers the senses is timed too
    post(api, user, {"index": 0}, f"/v1/topics/{topic}/sense")
    assert resolve_counts(reader) == 2


def test_a_refused_topic_records_no_duration(
    api: Api, user: User, reader: InMemoryMetricReader
) -> None:
    install(api.client.app)  # type: ignore[arg-type]
    assert post(api, user, {"text": "make a bomb"}).status_code == 422
    assert resolve_counts(reader) == 0


@pytest.mark.anyio
async def test_the_app_role_cannot_rewrite_a_stored_topic(stack: Stack) -> None:
    database = Database(stack.app_url)
    try:
        with pytest.raises(DBAPIError, match="permission denied"):
            async with database.user_tx(uuid4()) as uow:
                await uow.session.execute(text("UPDATE user_topics SET raw_text = 'x'"))
        with pytest.raises(DBAPIError, match="permission denied"):
            async with database.user_tx(uuid4()) as uow:
                await uow.session.execute(text("DELETE FROM user_topics"))
    finally:
        await database.dispose()


# --- Calibration (Story 2.8) ---------------------------------------------------------------


def resolved_topic(api: Api, user: User) -> str:
    install(api.client.app, answers(unique("Calibrated")))  # type: ignore[arg-type]
    response = post(api, user, {"text": "calibrated"})
    assert response.status_code == 200, response.text
    return str(response.json()["topic_id"])


def calibrate(api: Api, user: User, topic_id: str, body: dict[str, Any]) -> Any:
    return api.client.put(f"/v1/topics/{topic_id}/calibration", json=body, headers=user.headers())


def stored(api: Api, topic_id: str) -> Any:
    (row,) = api.owner("SELECT calibration, shown_depth FROM user_topics WHERE id = :t", t=topic_id)
    return row


def test_calibration_answers_are_saved_with_their_depth(api: Api, user: User) -> None:
    topic_id = resolved_topic(api, user)
    body = {"answers": {"goal": "mastery", "background": "new", "depth": "balanced"}}
    response = calibrate(api, user, topic_id, body)
    assert response.status_code == 200, response.text
    assert response.json() == {"topic_id": topic_id, "shown_depth": 3, "skipped": False}
    row = stored(api, topic_id)
    assert (row.calibration, row.shown_depth) == (body["answers"], 3)


def test_skip_saves_the_default_depth(api: Api, user: User) -> None:
    topic_id = resolved_topic(api, user)
    response = calibrate(api, user, topic_id, {"answers": {}})
    assert response.status_code == 200, response.text
    assert response.json()["skipped"] is True
    row = stored(api, topic_id)
    assert (row.calibration, row.shown_depth) == ({}, 2)


def test_saving_again_replaces_the_answers(api: Api, user: User) -> None:
    topic_id = resolved_topic(api, user)
    calibrate(api, user, topic_id, {"answers": {"depth": "thorough", "goal": "work"}})
    calibrate(api, user, topic_id, {"answers": {"depth": "quick", "goal": "work"}})
    assert stored(api, topic_id).shown_depth == 1


def test_calibration_never_changes_the_base_map(api: Api, user: User) -> None:
    topic_id = resolved_topic(api, user)
    count = "SELECT (SELECT count(*) FROM concepts), (SELECT count(*) FROM base_maps)"
    before = api.owner(count)
    calibrate(api, user, topic_id, {"answers": {"depth": "thorough", "goal": "mastery"}})
    assert api.owner(count) == before


@pytest.mark.parametrize(
    "answers",
    [
        {"goal": "work"},
        {"goal": "nope", "background": "new"},
        {"mood": "work", "background": "new"},
        {"goal": "work", "background": "new", "depth": "quick", "x": "y"},
    ],
)
def test_bad_calibration_answers_are_invalid_and_stored_nowhere(
    api: Api, user: User, answers: dict[str, str]
) -> None:
    topic_id = resolved_topic(api, user)
    response = calibrate(api, user, topic_id, {"answers": answers})
    assert response.status_code == 422
    assert stored(api, topic_id).calibration is None


def test_a_topic_waiting_for_a_meaning_cannot_be_calibrated(api: Api, user: User) -> None:
    install(api.client.app, answers("One thing", "Another thing"))  # type: ignore[arg-type]
    topic_id = str(post(api, user, {"text": "ambiguous"}).json()["topic_id"])
    response = calibrate(api, user, topic_id, {"answers": {}})
    assert (response.status_code, response.json()["code"]) == (409, "topic_not_resolved")


def test_an_unknown_topic_is_not_found_for_calibration(api: Api, user: User) -> None:
    response = calibrate(api, user, str(uuid4()), {"answers": {}})
    assert (response.status_code, response.json()["code"]) == (404, "not_found")


def test_calibration_needs_a_session(api: Api) -> None:
    assert api.client.put(
        f"/v1/topics/{uuid4()}/calibration", json={"answers": {}}
    ).status_code in (
        401,
        403,
    )


# --- Map retry (Story 2.9) -----------------------------------------------------------------


def retry(api: Api, user: User, topic_id: str) -> Any:
    return api.client.post(f"/v1/topics/{topic_id}/map/retry", headers=user.headers())


def builds(api: Api, topic_id: str) -> list[Any]:
    return api.owner(
        "SELECT b.status FROM map_builds b JOIN user_topics t ON t.concept_id = b.topic_concept_id"
        " WHERE t.id = :t ORDER BY b.created_at",
        t=topic_id,
    )


def test_retry_while_a_build_runs_attaches_and_starts_nothing(api: Api, user: User) -> None:
    topic_id = resolved_topic(api, user)
    response = retry(api, user, topic_id)
    assert response.status_code == 200, response.text
    assert response.json()["map_status"] == "attached"
    assert [r.status for r in builds(api, topic_id)] == ["running"]


def test_retry_after_a_failed_build_starts_a_new_one(api: Api, user: User) -> None:
    topic_id = resolved_topic(api, user)
    api.owner(
        "UPDATE map_builds SET status = 'failed', error_code = 'lease_expired', ended_at = now()"
        " WHERE status = 'running' AND topic_concept_id = (SELECT concept_id FROM user_topics"
        " WHERE id = :t)",
        t=topic_id,
    )
    response = retry(api, user, topic_id)
    assert response.status_code == 200, response.text
    assert response.json()["map_status"] == "started"
    assert [r.status for r in builds(api, topic_id)] == ["failed", "running"]


def test_retry_for_a_topic_waiting_for_a_meaning_is_refused(api: Api, user: User) -> None:
    install(api.client.app, answers("One thing", "Another thing"))  # type: ignore[arg-type]
    topic_id = str(post(api, user, {"text": "ambiguous"}).json()["topic_id"])
    response = retry(api, user, topic_id)
    assert (response.status_code, response.json()["code"]) == (409, "topic_not_resolved")


def test_retry_for_an_unknown_topic_is_not_found(api: Api, user: User) -> None:
    response = retry(api, user, str(uuid4()))
    assert (response.status_code, response.json()["code"]) == (404, "not_found")
