"""The sessions page's pure helpers: device label, country code and paging cursor."""

from datetime import UTC, datetime

import pytest

from synapse.identity.core import devices
from synapse.identity.core.devices import Cursor
from synapse.platform.ids import new_id

CHROME_WINDOWS = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)
EDGE_WINDOWS = CHROME_WINDOWS + " Edg/131.0.0.0"
FIREFOX_LINUX = "Mozilla/5.0 (X11; Linux x86_64; rv:133.0) Gecko/20100101 Firefox/133.0"
SAFARI_IPHONE = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 18_1 like Mac OS X) AppleWebKit/605.1.15 "
    "(KHTML, like Gecko) Version/18.1 Mobile/15E148 Safari/604.1"
)
CHROME_ANDROID = (
    "Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Mobile Safari/537.36"
)
SAFARI_MAC = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 "
    "(KHTML, like Gecko) Version/18.1 Safari/605.1.15"
)


@pytest.mark.parametrize(
    ("agent", "label"),
    [
        (CHROME_WINDOWS, "Chrome on Windows"),
        (EDGE_WINDOWS, "Edge on Windows"),
        (FIREFOX_LINUX, "Firefox on Linux"),
        (SAFARI_IPHONE, "Safari on iOS"),
        (CHROME_ANDROID, "Chrome on Android"),
        (SAFARI_MAC, "Safari on macOS"),
        ("curl/8.5.0", devices.UNKNOWN_DEVICE),
        ("", devices.UNKNOWN_DEVICE),
        (None, devices.UNKNOWN_DEVICE),
        ("Windows only", "Windows"),
    ],
)
def test_device_label(agent: str | None, label: str) -> None:
    assert devices.device_label(agent) == label


@pytest.mark.parametrize(
    ("value", "code"),
    [
        ("de", "DE"),
        (" us ", "US"),
        ("GB", "GB"),
        ("XX", None),
        ("T1", None),
        ("", None),
        ("DEU", None),
        ("1A", None),
        ("é", None),
        ("ß", None),
        (None, None),
    ],
)
def test_country_code(value: str | None, code: str | None) -> None:
    assert devices.country_code(value) == code


def test_cursor_round_trips() -> None:
    cursor = Cursor(datetime(2026, 12, 2, 10, 30, 1, 123456, tzinfo=UTC), new_id())
    text = devices.encode_cursor(cursor)
    assert "=" not in text
    assert devices.decode_cursor(text) == cursor


@pytest.mark.parametrize(
    "value",
    ["", "abc", "!!!", "bm90LWEtY3Vyc29y", "MjAyNi0xMi0wMnx4", "MjAyNi0xMi0wMlQxMDowMDowMHw="],
)
def test_a_cursor_that_is_not_ours_decodes_to_none(value: str) -> None:
    assert devices.decode_cursor(value) is None


def test_a_cursor_without_a_zone_is_refused() -> None:
    naive = f"2026-12-02T10:00:00|{new_id()}".encode()
    import base64

    assert devices.decode_cursor(base64.urlsafe_b64encode(naive).decode()) is None
