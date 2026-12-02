import io
import json
import urllib.error
import urllib.request
from collections.abc import Callable
from email.message import Message
from typing import Any

import pytest

from synapse.cli.main import main as cli_main
from synapse.cli.smoke import BROWSER_HEADERS, SmokeError, main, run
from synapse.http.app import CORS_ALLOWED_HEADERS

EMAIL = "smoke+canary@example.com"
PASSWORD = "canary-password-123"
ORIGIN = "https://app.example.com"
ENV = {"API_BASE_URL": "https://api.example.com/", "SMOKE_EMAIL": EMAIL, "SMOKE_PASSWORD": PASSWORD}


class Reply:
    def __init__(self, status: int, body: bytes = b"", headers: dict[str, str] | None = None):
        self.status = status
        self._body = body
        self.headers = Message()
        for name, value in (headers or {}).items():
            self.headers[name] = value

    def __enter__(self) -> "Reply":
        return self

    def __exit__(self, *_: object) -> None:
        return None

    def read(self) -> bytes:
        return self._body


def preflight_headers(**overrides: str) -> dict[str, str]:
    headers = {
        "Access-Control-Allow-Origin": ORIGIN,
        "Access-Control-Allow-Credentials": "true",
        "Access-Control-Allow-Headers": BROWSER_HEADERS,
    }
    return {**headers, **overrides}


def server(
    replies: dict[str, Reply | int] | None = None,
) -> Callable[[urllib.request.Request], Any]:
    """Answer by `METHOD path`; an int is an HTTP error with that status."""
    me = Reply(200, json.dumps({"email": EMAIL}).encode())
    table: dict[str, Reply | int] = {
        "GET /readyz": Reply(200),
        "POST /v1/auth/sign-up": Reply(202),
        "POST /v1/auth/sign-in": Reply(200, b"{}"),
        "GET /v1/me": me,
        "OPTIONS /v1/me": Reply(200, headers=preflight_headers()),
    }
    table.update(replies or {})

    def opener(request: urllib.request.Request) -> Any:
        path = request.full_url.removeprefix("https://api.example.com")
        reply = table[f"{request.get_method()} {path}"]
        if isinstance(reply, int):
            raise urllib.error.HTTPError(
                request.full_url, reply, "x", Message(), io.BytesIO(b"canary")
            )
        return reply

    return opener


def test_every_step_passes() -> None:
    assert run({**ENV, "WEB_BASE_URL": ORIGIN}, server()) == [
        "readyz",
        "sign-up",
        "sign-in",
        "me",
        "cors",
    ]


def test_cors_is_skipped_without_a_web_origin() -> None:
    assert run(ENV, server())[-1] == "me"


@pytest.mark.parametrize(
    ("replies", "message"),
    [
        ({"GET /readyz": 503}, "readyz: expected 200, got 503"),
        ({"POST /v1/auth/sign-up": 429}, "sign-up: expected 202, got 429"),
        ({"POST /v1/auth/sign-in": 401}, "sign-in: expected 200, got 401"),
        ({"GET /v1/me": 401}, "me: expected 200, got 401"),
    ],
)
def test_a_failed_step_names_itself_and_no_body(replies: dict[str, int], message: str) -> None:
    with pytest.raises(SmokeError) as caught:
        run(ENV, server(dict(replies)))
    assert str(caught.value) == message


def test_me_for_another_account_fails() -> None:
    other = Reply(200, json.dumps({"email": "someone@else.test"}).encode())
    with pytest.raises(SmokeError, match="different account"):
        run(ENV, server({"GET /v1/me": other}))


@pytest.mark.parametrize(
    ("headers", "message"),
    [
        (preflight_headers(**{"Access-Control-Allow-Origin": "https://evil.test"}), "not allowed"),
        (preflight_headers(**{"Access-Control-Allow-Credentials": "false"}), "credentials"),
        (preflight_headers(**{"Access-Control-Allow-Headers": "content-type"}), "traceparent"),
    ],
)
def test_preflight_must_allow_the_origin_credentials_and_headers(
    headers: dict[str, str], message: str
) -> None:
    with pytest.raises(SmokeError, match=message):
        run(
            {**ENV, "WEB_BASE_URL": ORIGIN}, server({"OPTIONS /v1/me": Reply(200, headers=headers)})
        )


@pytest.mark.parametrize("body", [b"<html>", b"[]", b"null"])
def test_an_unreadable_me_answer_is_a_smoke_error(body: bytes) -> None:
    with pytest.raises(SmokeError, match="me: the answer is not"):
        run(ENV, server({"GET /v1/me": Reply(200, body)}))


def test_a_preflight_that_gets_no_answer_is_a_smoke_error() -> None:
    answer = server()

    def opener(request: urllib.request.Request) -> Any:
        if request.get_method() == "OPTIONS":
            raise urllib.error.URLError("canary")
        return answer(request)

    with pytest.raises(SmokeError) as caught:
        run({**ENV, "WEB_BASE_URL": ORIGIN}, opener)
    assert str(caught.value) == "cors preflight: no answer (URLError)"


def test_every_header_smoke_checks_is_one_the_api_allows() -> None:
    allowed = {name.lower() for name in CORS_ALLOWED_HEADERS}
    assert set(BROWSER_HEADERS.split(", ")) <= allowed


@pytest.mark.parametrize("missing", ["API_BASE_URL", "SMOKE_EMAIL", "SMOKE_PASSWORD"])
def test_missing_setting_is_named(missing: str) -> None:
    env = {k: v for k, v in ENV.items() if k != missing}
    with pytest.raises(SmokeError, match=f"missing setting {missing}"):
        run(env, server())


def test_output_never_holds_the_account() -> None:
    lines: list[str] = []
    assert main({k: v for k, v in ENV.items() if k != "SMOKE_PASSWORD"}, lines.append) == 1
    assert main({**ENV, "API_BASE_URL": "ftp://x"}, lines.append) == 1
    assert all("canary" not in line for line in lines)
    assert lines[0] == "Smoke check failed: missing setting SMOKE_PASSWORD."


def test_cli_runs_the_smoke_check(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("API_BASE_URL", raising=False)
    assert cli_main(["smoke"]) == 1
    assert capsys.readouterr().out.splitlines() == [
        "Smoke check failed: missing setting API_BASE_URL."
    ]
