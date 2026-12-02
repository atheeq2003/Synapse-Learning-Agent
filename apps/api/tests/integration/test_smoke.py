"""`synapse smoke` against the real app: a live server on a socket, Postgres and Redis."""

import socket
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager

import pytest
import uvicorn
from fastapi import FastAPI

from synapse.cli.main import main
from synapse.http.app import create_app
from tests.integration.conftest import Stack
from tests.integration.test_identity import unique_email

pytestmark = pytest.mark.integration

WEB = "https://app.synapse.test"
PASSWORD = "smoke-test-password-123"


@contextmanager
def serve(app: FastAPI) -> Iterator[str]:
    """Run the app on a free local port, as a deployed API would answer, and give its address."""
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, log_level="warning", lifespan="on"))
    thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
    thread.start()
    try:
        deadline = time.monotonic() + 20
        while not server.started:
            assert thread.is_alive() and time.monotonic() < deadline, "the server did not start"
            time.sleep(0.05)
        yield f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        thread.join(timeout=20)
        sock.close()


def last_line(text: str) -> str:
    """The CLI's own answer: the API runs in this process and writes its JSON logs to stdout too."""
    return [line for line in text.splitlines() if not line.startswith("{")][-1]


def smoke_env(monkeypatch: pytest.MonkeyPatch, api: str, email: str, web: str | None) -> None:
    monkeypatch.setenv("API_BASE_URL", api)
    monkeypatch.setenv("SMOKE_EMAIL", email)
    monkeypatch.setenv("SMOKE_PASSWORD", PASSWORD)
    if web is None:
        monkeypatch.delenv("WEB_BASE_URL", raising=False)
    else:
        monkeypatch.setenv("WEB_BASE_URL", web)


def test_smoke_passes_against_the_real_app_and_the_account_can_be_removed(
    stack: Stack, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    email = unique_email()
    app = create_app(stack.settings(web_base_url=WEB, cookie_secure="false"))
    with serve(app) as api:
        smoke_env(monkeypatch, api, email, WEB)
        assert main(["smoke"]) == 0
    out = capsys.readouterr()
    assert last_line(out.out) == "Smoke check passed: readyz, sign-up, sign-in, me, cors."
    for secret in (email, PASSWORD):
        assert secret not in out.out + out.err

    # The cleanup step that follows the check in the deploy job removes exactly that account.
    stack.env(monkeypatch)
    assert main(["maint", "delete-user", "--email", email.upper()]) == 0
    assert last_line(capsys.readouterr().out) == "Deleted 1 user."


def test_smoke_names_a_web_origin_the_api_does_not_allow(
    stack: Stack, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    app = create_app(stack.settings(web_base_url=WEB, cookie_secure="false"))
    with serve(app) as api:
        smoke_env(monkeypatch, api, unique_email(), "https://elsewhere.synapse.test")
        assert main(["smoke"]) == 1
    # The CORS layer refuses a preflight from an origin it does not know with a 400.
    assert last_line(capsys.readouterr().out) == "Smoke check failed: cors preflight: got 400."


def test_smoke_fails_on_secure_cookies_over_plain_http(
    stack: Stack, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # A deploy that forgot `COOKIE_SECURE=false` on a plain-http address cannot keep a session.
    app = create_app(stack.settings(cookie_secure="true"))
    with serve(app) as api:
        smoke_env(monkeypatch, api, unique_email(), None)
        assert main(["smoke"]) == 1
    assert last_line(capsys.readouterr().out) == "Smoke check failed: me: expected 200, got 401."


def test_smoke_reports_an_api_that_is_not_running(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()  # nothing listens here now
    smoke_env(monkeypatch, f"http://127.0.0.1:{port}", unique_email(), None)
    assert main(["smoke"]) == 1
    assert last_line(capsys.readouterr().out) == "Smoke check failed: readyz: no answer (URLError)."
