"""The access log's paging cursor: pure, no database."""

import base64
from datetime import UTC, datetime
from uuid import UUID

import pytest

from synapse.audit.core.access_log import Cursor, decode_cursor, encode_cursor

WHEN = datetime(2026, 12, 9, 10, 30, 15, 123456, tzinfo=UTC)
IDENT = UUID("018f0000-0000-7000-8000-000000000001")


def _raw(text: str) -> str:
    return base64.urlsafe_b64encode(text.encode()).decode().rstrip("=")


def test_a_cursor_round_trips() -> None:
    cursor = Cursor(WHEN, IDENT)
    assert decode_cursor(encode_cursor(cursor)) == cursor


def test_the_encoded_cursor_is_url_safe() -> None:
    encoded = encode_cursor(Cursor(WHEN, IDENT))
    assert "+" not in encoded and "/" not in encoded and "=" not in encoded


@pytest.mark.parametrize("value", ["", "nope", "!!!", _raw("no separator here")])
def test_anything_else_is_not_a_cursor(value: str) -> None:
    assert decode_cursor(value) is None


def test_a_timestamp_without_a_zone_is_refused() -> None:
    assert decode_cursor(_raw(f"2026-12-09T10:30:15|{IDENT}")) is None


def test_a_bad_identifier_is_refused() -> None:
    assert decode_cursor(_raw(f"{WHEN.isoformat()}|not-a-uuid")) is None
