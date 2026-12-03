from uuid import uuid4

import pytest

from synapse.audit.core.events import Actor, EventType


def test_an_operator_actor_has_no_user_id() -> None:
    actor = Actor.operator()
    assert (actor.kind, actor.user_id) == ("operator", None)


def test_a_user_actor_needs_an_id_and_the_others_must_have_none() -> None:
    assert Actor.user(uuid4()).kind == "user"
    with pytest.raises(ValueError, match="actor"):
        Actor("user")
    with pytest.raises(ValueError, match="actor"):
        Actor("operator", uuid4())


def test_the_breaker_limit_event_is_in_the_vocabulary() -> None:
    assert str(EventType.BREAKER_LIMIT_SET) == "breaker_limit_set"
