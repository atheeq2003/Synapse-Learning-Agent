"""`GET /v1/topics/{topic_id}/map/stream`: the topic's map as server-sent events (AD-10)."""

import time
from typing import Annotated, Any, Final
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Request
from fastapi.responses import StreamingResponse

from synapse.graph.mapstream import MapStreamer
from synapse.http import stream_slots
from synapse.http.client import SIGNED_IN_LIMIT, Limit, rate_limited
from synapse.http.effects import effects
from synapse.http.session import CurrentSession

router = APIRouter(dependencies=[SIGNED_IN_LIMIT])

# The schema every `data:` line of the stream follows; `build_app` adds it and the models.
EVENT_SCHEMA: Final = "MapStreamEvent"

STREAM_RESPONSES: Final[dict[int | str, dict[str, Any]]] = {
    200: {
        "description": (
            "`text/event-stream`. Each event has `event: <type>`, a JSON `data:` line shaped"
            " like `MapStreamEvent`, and, when it came from a live build, an `id:` to resume"
            " from with `Last-Event-ID`. Lines starting with `:` are pings."
        ),
        "content": {
            "text/event-stream": {"schema": {"$ref": f"#/components/schemas/{EVENT_SCHEMA}"}}
        },
    }
}


def received() -> float:
    """When the API got the request (a dependency, so it runs before authentication)."""
    return time.perf_counter()


@router.get(
    "/topics/{topic_id}/map/stream",
    openapi_extra=effects("read"),
    response_class=StreamingResponse,
    responses=STREAM_RESPONSES,
)
async def get_map_stream(
    topic_id: UUID,
    request: Request,
    started: Annotated[float, Depends(received)],
    _limit: Annotated[Limit, Depends(rate_limited("map_stream", per_user=True))],
    principal: CurrentSession,
    last_event_id: Annotated[
        str | None, Header(alias="Last-Event-ID", description="Entry id to resume after.")
    ] = None,
) -> StreamingResponse:
    """Stream the topic's map: nodes and edges as they are accepted, then `map.done`.

    A cached map comes from Postgres with no model call. Reconnect with `Last-Event-ID` to get
    only what you missed; if the build's stream has expired you get `map.reset` and a snapshot.
    404 `not_found` for a topic that is not yours; 409 `topic_not_resolved` while it waits for a
    meaning.
    """
    streamer: MapStreamer = request.app.state.map_streamer
    plan = await streamer.open(principal.uow, topic_id=topic_id, last_event_id=last_event_id)
    slot = await stream_slots.take(request, principal)
    return StreamingResponse(
        stream_slots.held(
            request, slot, streamer.frames(plan, started=started, signed_in=principal.signed_in)
        ),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no"},
    )
