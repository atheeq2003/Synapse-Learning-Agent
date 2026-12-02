"""Post-deploy smoke check against a running API, using only the standard library.

Signs up a throwaway account, signs in and reads `/v1/me`; when a web origin is given it also
checks the browser (CORS) preflight. It prints step names only: never the address, the password,
a cookie or a response body. Removing the account is a separate step (`synapse maint
delete-user`), so a failure here still leaves the cleanup to run.
"""

import json
import sys
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping
from http.cookiejar import CookieJar
from typing import Any, Final

# What the browser sends from the web app (traces, request ids and the CSRF header).
BROWSER_HEADERS: Final = (
    "traceparent, baggage, sentry-trace, x-request-id, x-synapse-csrf, content-type"
)
TIMEOUT_SECONDS: Final = 20


class SmokeError(Exception):
    """A step failed. The message names the step and the status, never a body."""


Opener = Callable[[urllib.request.Request], Any]


def _json_request(url: str, payload: dict[str, str] | None = None) -> urllib.request.Request:
    data = None if payload is None else json.dumps(payload).encode()
    headers = {"Content-Type": "application/json"} if data else {}
    return urllib.request.Request(url, data=data, headers=headers)  # noqa: S310 - https or http only


def _call(opener: Opener, request: urllib.request.Request, step: str, expected: int) -> bytes:
    try:
        with opener(request) as response:
            status, body = response.status, response.read()
    except urllib.error.HTTPError as error:
        status, body = error.code, b""
    except (urllib.error.URLError, OSError) as error:
        raise SmokeError(f"{step}: no answer ({type(error).__name__})") from None
    if status != expected:
        raise SmokeError(f"{step}: expected {expected}, got {status}")
    return bytes(body)


def check_preflight(opener: Opener, api: str, origin: str) -> None:
    request = urllib.request.Request(  # noqa: S310
        f"{api}/v1/me",
        method="OPTIONS",
        headers={
            "Origin": origin,
            "Access-Control-Request-Method": "GET",
            "Access-Control-Request-Headers": BROWSER_HEADERS,
        },
    )
    try:
        with opener(request) as response:
            status, headers = response.status, response.headers
    except urllib.error.HTTPError as error:
        raise SmokeError(f"cors preflight: got {error.code}") from None
    except (urllib.error.URLError, OSError) as error:
        raise SmokeError(f"cors preflight: no answer ({type(error).__name__})") from None
    allowed = {
        h.strip().lower() for h in headers.get("Access-Control-Allow-Headers", "").split(",")
    }
    missing = [h for h in BROWSER_HEADERS.split(", ") if h not in allowed]
    if status != 200 or headers.get("Access-Control-Allow-Origin") != origin:
        raise SmokeError("cors preflight: the web origin is not allowed")
    if headers.get("Access-Control-Allow-Credentials") != "true":
        raise SmokeError("cors preflight: credentials are not allowed")
    if missing:
        raise SmokeError(f"cors preflight: headers not allowed: {', '.join(missing)}")


def run(env: Mapping[str, str], opener: Opener | None = None) -> list[str]:
    """Run every step; return the names of the steps that passed, or raise `SmokeError`."""
    try:
        api = env["API_BASE_URL"].rstrip("/")
        email, password = env["SMOKE_EMAIL"], env["SMOKE_PASSWORD"]
    except KeyError as error:
        raise SmokeError(f"missing setting {error.args[0]}") from None
    if urllib.parse.urlparse(api).scheme not in {"http", "https"}:
        raise SmokeError("API_BASE_URL must be an http(s) address")
    if opener is None:
        opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(CookieJar())).open
    passed: list[str] = []
    _call(opener, urllib.request.Request(f"{api}/readyz"), "readyz", 200)  # noqa: S310
    passed.append("readyz")
    credentials = {"email": email, "password": password}
    _call(opener, _json_request(f"{api}/v1/auth/sign-up", credentials), "sign-up", 202)
    passed.append("sign-up")
    _call(opener, _json_request(f"{api}/v1/auth/sign-in", credentials), "sign-in", 200)
    passed.append("sign-in")
    body = _call(opener, urllib.request.Request(f"{api}/v1/me"), "me", 200)  # noqa: S310
    try:
        me = json.loads(body)
    except ValueError:
        raise SmokeError("me: the answer is not JSON") from None
    if not isinstance(me, dict):
        raise SmokeError("me: the answer is not an object")
    if me.get("email") != email.strip().lower():
        raise SmokeError("me: signed in as a different account")
    passed.append("me")
    origin = env.get("WEB_BASE_URL", "").rstrip("/")
    if origin:
        check_preflight(opener, api, origin)
        passed.append("cors")
    return passed


def main(env: Mapping[str, str], out: Callable[[str], object] = print) -> int:
    try:
        passed = run(env)
    except SmokeError as error:
        out(f"Smoke check failed: {error}.")
        return 1
    out(f"Smoke check passed: {', '.join(passed)}.")
    return 0


if __name__ == "__main__":
    import os

    sys.exit(main(os.environ))
