"""The demo account's pure rules: its address, session length and the key of a visitor session."""

import hashlib

import pytest

from synapse.http.effects import declared_effects, effects
from synapse.identity.core import emails
from synapse.identity.core.demo import DEMO_EMAIL, DEMO_SESSION_TTL_SECONDS, demo_session_key


def test_the_demo_session_lasts_two_hours() -> None:
    assert DEMO_SESSION_TTL_SECONDS == 7200


def test_the_demo_address_is_a_normalized_reserved_address() -> None:
    assert emails.normalize(DEMO_EMAIL) == DEMO_EMAIL
    assert DEMO_EMAIL.endswith(".invalid")


def test_a_visitor_session_is_kept_under_the_digest_prefix() -> None:
    digest = hashlib.sha256(b"a cookie token").hexdigest()
    assert demo_session_key(digest) == f"syn:demosess:{digest}"


@pytest.mark.parametrize("bad", ["", "abc", "A" * 64, "g" * 64, "0" * 63, "0" * 65])
def test_a_key_needs_a_lowercase_hex_digest(bad: str) -> None:
    with pytest.raises(ValueError, match="64 lowercase hex"):
        demo_session_key(bad)


class _Route:
    def __init__(self, openapi_extra: dict[str, object] | None) -> None:
        self.openapi_extra = openapi_extra


def test_declared_effects_reads_a_route_and_treats_a_missing_one_as_none() -> None:
    assert declared_effects(_Route(effects("write", "llm"))) == {"write", "llm"}
    assert declared_effects(_Route(None)) == frozenset()
    assert declared_effects(None) == frozenset()
