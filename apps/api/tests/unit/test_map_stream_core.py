"""The pure parts of the map stream: SSE text, the event models and their OpenAPI entries."""

import json
from uuid import UUID, uuid4

import pytest
from pydantic import ValidationError

from synapse.graph.core.events import (
    EVENT_MODELS,
    MapDone,
    MapEdge,
    MapEvent,
    MapFailed,
    MapNode,
    MapPath,
    MapProgress,
    MapReset,
    MapStates,
    NodeState,
    fields,
    parse_event,
)
from synapse.graph.core.sse import comment, frame, parse_last_event_id
from synapse.http.app import build_app


def test_a_frame_has_id_event_and_data() -> None:
    assert frame("map.node", '{"a":1}', "12-3") == 'id: 12-3\nevent: map.node\ndata: {"a":1}\n\n'
    assert frame("map.reset", "{}") == "event: map.reset\ndata: {}\n\n"


def test_a_comment_is_one_line() -> None:
    assert comment("ping") == ": ping\n\n"
    with pytest.raises(ValueError, match="one line"):
        comment("a\nb")


@pytest.mark.parametrize(
    ("event", "data", "entry_id"),
    [
        ("a\nb", "{}", None),
        ("a", "x\ny", None),
        ("a", "{}", "1\n2"),
        ("a\rb", "{}", None),
        ("a", "x\ry", None),
        ("a", "{}", "1\r2"),
    ],
)
def test_a_frame_field_cannot_break_the_framing(
    event: str, data: str, entry_id: str | None
) -> None:
    with pytest.raises(ValueError, match="one line"):
        frame(event, data, entry_id)


@pytest.mark.parametrize(
    ("header", "expected"),
    [
        (None, None),
        ("", None),
        ("1733-0", "1733-0"),
        (" 1733-12 ", "1733-12"),
        ("1733", None),
        ("a-b", None),
        ("1-2-3", None),
        ("1-0\nx", None),
        ("18446744073709551615-18446744073709551615", "18446744073709551615-18446744073709551615"),
        ("18446744073709551616-0", None),
        ("0-18446744073709551616", None),
        ("99999999999999999999-0", None),
    ],
)
def test_last_event_id_must_be_a_stream_entry_id(header: str | None, expected: str | None) -> None:
    assert parse_last_event_id(header) == expected


def test_every_event_round_trips_through_its_stored_form() -> None:
    events: list[MapEvent] = [
        MapNode(ref="a", name="A", description="d", depth=1),
        MapEdge(src="a", dst="b"),
        MapProgress(nodes=2, edges=1),
        MapStates(
            nodes=[
                NodeState(
                    ref="a", concept_id=UUID(int=1), state="learned", visible=False, revealable=True
                )
            ],
            known_hidden=1,
        ),
        MapPath(order=["a", "b"]),
        MapReset(),
        MapDone(base_map_id=uuid4(), nodes=2, edges=1, dropped_edges=[]),
        MapFailed(code="not_started"),
    ]
    assert {type(e) for e in events} == set(EVENT_MODELS)
    for event in events:
        stored = fields(event)
        assert stored["type"] == event.type
        assert parse_event(stored["data"]) == event
        assert json.loads(stored["data"])["v"] == 1


def test_an_unknown_event_is_refused() -> None:
    with pytest.raises(ValidationError):
        parse_event('{"v": 1, "type": "map.unknown"}')
    with pytest.raises(ValidationError):
        parse_event('{"v": 2, "type": "map.reset"}')


def test_the_event_models_are_in_the_openapi_components() -> None:
    schemas = build_app().openapi()["components"]["schemas"]
    names = {model.__name__ for model in EVENT_MODELS}
    assert names == {
        "MapNode",
        "MapEdge",
        "MapProgress",
        "MapStates",
        "MapPath",
        "MapReset",
        "MapDone",
        "MapFailed",
    }
    assert names <= set(schemas) and {"DroppedEdge", "NodeState"} <= set(schemas)
    union = schemas["MapStreamEvent"]
    assert len(union["oneOf"]) == 8
    assert union["discriminator"]["mapping"]["map.reset"] == "#/components/schemas/MapReset"
    response = build_app().openapi()["paths"]["/v1/topics/{topic_id}/map/stream"]["get"][
        "responses"
    ]["200"]
    assert response["content"]["text/event-stream"]["schema"] == {
        "$ref": "#/components/schemas/MapStreamEvent"
    }
