"""A fake GitHub and Google for the OAuth tests: an httpx transport, and the browser's two steps.

The real `OAuthClient` (Authlib over httpx) runs against `FakeProvider.transport`, so the tests
cover the authorization URL, PKCE, the token exchange and the profile reads, with no network.
"""

import json
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx2

from synapse.http.session import SESSION_COOKIE
from synapse.http.v1.oauth import STATE_COOKIE
from synapse.platform.oauth import OAuthClient
from tests.integration.test_identity import Api

CLIENT_ID = "test-client-id"
CLIENT_SECRET = "test-client-secret"
API_BASE = "https://api.synapse.test"
OAUTH_SETTINGS = {
    "github_client_id": CLIENT_ID,
    "github_client_secret": CLIENT_SECRET,
    "google_client_id": CLIENT_ID,
    "google_client_secret": CLIENT_SECRET,
    "api_base_url": API_BASE,
}


@dataclass
class Grant:
    provider: str
    subject: str
    email: str
    verified: bool


@dataclass
class FakeProvider:
    grants: dict[str, Grant] = field(default_factory=dict)
    token_requests: list[dict[str, str]] = field(default_factory=list)
    github_emails: list[dict[str, Any]] | None = None  # replaces the single address when set
    _count: int = 0

    def grant(self, provider: str, subject: str, email: str, *, verified: bool = True) -> str:
        """Make a code the provider will accept; returns it."""
        self._count += 1
        code = f"code-{self._count}"
        self.grants[code] = Grant(provider, subject, email, verified)
        return code

    @property
    def transport(self) -> httpx2.MockTransport:
        return httpx2.MockTransport(self._handle)

    def _handle(self, request: httpx2.Request) -> httpx2.Response:
        url = request.url
        if request.method == "POST" and url.path in ("/login/oauth/access_token", "/token"):
            form = {key: values[0] for key, values in parse_qs(request.content.decode()).items()}
            self.token_requests.append(form)
            grant = self.grants.get(form.get("code", ""))
            ok = (
                grant is not None
                and form.get("client_id") == CLIENT_ID
                and form.get("client_secret") == CLIENT_SECRET
                and bool(form.get("code_verifier"))
            )
            if not ok:
                return httpx2.Response(400, json={"error": "bad_verification_code"})
            return httpx2.Response(
                200, json={"access_token": f"token-{form['code']}", "token_type": "bearer"}
            )
        authorization = request.headers.get("authorization", "")
        grant = self.grants.get(authorization.removeprefix("Bearer token-"))
        if grant is None:
            return httpx2.Response(401, json={"message": "Bad credentials"})
        if url.host == "api.github.com" and url.path == "/user":
            return httpx2.Response(200, json={"id": int(grant.subject), "login": "someone"})
        if url.host == "api.github.com" and url.path == "/user/emails":
            entries = (
                self.github_emails
                if self.github_emails is not None
                else [{"email": grant.email, "primary": True, "verified": grant.verified}]
            )
            return httpx2.Response(200, json=entries)
        if url.host == "openidconnect.googleapis.com":
            return httpx2.Response(
                200,
                json={"sub": grant.subject, "email": grant.email, "email_verified": grant.verified},
            )
        return httpx2.Response(404, json={})


def install(api: Api) -> FakeProvider:
    """Point the app's OAuth client at a new fake provider."""
    provider = FakeProvider()
    state = api.client.app.state  # type: ignore[attr-defined]
    state.oauth = OAuthClient(api.settings, state.redis, transport=provider.transport)
    state.fake_oauth = provider
    return provider


def begin(api: Api, provider: str, *, token: str | None = None) -> Any:
    """Step 1: the browser opens `start` (with its session cookie, when signed in)."""
    api.client.cookies.clear()  # the browser's jar: every call names its cookies
    headers = {} if token is None else {"Cookie": f"{SESSION_COOKIE}={token}"}
    response = api.client.get(
        f"/v1/auth/oauth/{provider}/start", headers=headers, follow_redirects=False
    )
    api.client.cookies.clear()  # the state cookie is passed explicitly to `finish`
    return response


def state_of(start: Any) -> str:
    return str(parse_qs(urlsplit(start.headers["location"]).query)["state"][0])


def finish(
    api: Api,
    provider: str,
    code: str,
    *,
    state: str,
    cookie_state: str | None = None,
    token: str | None = None,
    headers: dict[str, str] | None = None,
) -> Any:
    """Step 2: the provider sends the browser back to `callback`."""
    api.client.cookies.clear()
    cookies = [f"{STATE_COOKIE}={cookie_state or state}"]
    if token is not None:
        cookies.append(f"{SESSION_COOKIE}={token}")
    return api.client.get(
        f"/v1/auth/oauth/{provider}/callback",
        params={"code": code, "state": state},
        headers={**(headers or {}), "Cookie": "; ".join(cookies)},
        follow_redirects=False,
    )


def flow(
    api: Api,
    provider: str,
    code: str,
    *,
    token: str | None = None,
    headers: dict[str, str] | None = None,
) -> Any:
    """Both steps with matching state; the callback's response."""
    start = begin(api, provider, token=token)
    assert start.status_code == 302, start.text
    return finish(api, provider, code, state=state_of(start), token=token, headers=headers)


def body_of(response: Any) -> dict[str, Any]:
    parsed: dict[str, Any] = json.loads(response.text)
    return parsed
