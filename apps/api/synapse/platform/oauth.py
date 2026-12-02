"""OAuth sign-in with GitHub and Google: the authorization-code flow with PKCE, over Authlib.

`start` makes the provider's authorization URL and keeps the flow in Redis under the SHA-256 of
its random `state` for ten minutes. `finish` reads that entry exactly once (a replayed or unknown
state finds nothing), swaps the `code` for an access token, and reads the profile. The access
token is used for those reads and then dropped: it is never stored or logged.

Every failure is an `OAuthError` with no detail: provider answers may quote codes, tokens or
addresses, so none of it is kept.
"""

import hashlib
import json
import secrets
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Final
from uuid import UUID

import httpx2
import structlog
from authlib.common.security import generate_token
from authlib.integrations.httpx_client import AsyncOAuth2Client
from redis.asyncio import Redis

from synapse.platform.settings import OAuthProviderName, Settings

STATE_TTL_SECONDS: Final = 600
_STATE_KEY: Final = "oauth:state:"
_TIMEOUT_SECONDS: Final = 10.0

log = structlog.get_logger("synapse.platform")


class OAuthError(Exception):
    """The flow failed for any reason (denied, expired, provider error, no usable email)."""


@dataclass(frozen=True, slots=True)
class Profile:
    """What the provider says about the person. `email_verified` is the provider's own claim."""

    subject: str
    email: str
    email_verified: bool


@dataclass(frozen=True, slots=True)
class Flow:
    """What `start` remembered for `finish`: the PKCE verifier, and the signed-in user when
    this flow links a provider to an existing account."""

    provider: OAuthProviderName
    verifier: str
    link_user_id: UUID | None


@dataclass(frozen=True, slots=True)
class _Endpoints:
    authorize: str
    token: str
    scope: str


_ENDPOINTS: Final[dict[OAuthProviderName, _Endpoints]] = {
    "github": _Endpoints(
        authorize="https://github.com/login/oauth/authorize",
        token="https://github.com/login/oauth/access_token",  # noqa: S106
        scope="read:user user:email",
    ),
    "google": _Endpoints(
        authorize="https://accounts.google.com/o/oauth2/v2/auth",
        token="https://oauth2.googleapis.com/token",  # noqa: S106
        scope="openid email",
    ),
}
_GITHUB_USER: Final = "https://api.github.com/user"
_GITHUB_EMAILS: Final = "https://api.github.com/user/emails"
_GOOGLE_USERINFO: Final = "https://openidconnect.googleapis.com/v1/userinfo"


_Entry = tuple[str, bool, bool]  # (address, verified, primary)


def pick_github_email(entries: list[dict[str, Any]]) -> tuple[str, bool] | None:
    """The address to use from GitHub's `/user/emails`, and whether GitHub verified it.

    A verified primary address wins, then any verified one; only without those, the primary
    unverified one. None when GitHub lists nothing usable.
    """
    usable: list[_Entry] = [
        (str(entry["email"]), entry.get("verified") is True, entry.get("primary") is True)
        for entry in entries
        if isinstance(entry.get("email"), str) and entry["email"]
    ]
    wanted: tuple[Callable[[_Entry], bool], ...] = (
        lambda e: e[1] and e[2],  # verified primary
        lambda e: e[1],  # any verified
        lambda e: e[2],  # unverified primary
    )
    for matches in wanted:
        for entry in usable:
            if matches(entry):
                return entry[0], entry[1]
    return None


def _truthy(value: Any) -> bool:
    # Google has sent `email_verified` as a JSON boolean and, in older answers, as a string.
    return value is True or value == "true"


class OAuthClient:
    """The providers this instance has credentials for.

    `transport` is for tests; it is an `httpx2` transport because Authlib's client uses `httpx2`.
    """

    def __init__(
        self,
        settings: Settings,
        redis: Redis,
        transport: httpx2.AsyncBaseTransport | None = None,
    ) -> None:
        self._redis = redis
        self._transport = transport
        self._api_base = settings.api_base_url
        self._credentials: dict[OAuthProviderName, tuple[str, str]] = {}
        for name in settings.oauth_providers():
            client_id = getattr(settings, f"{name}_client_id")
            secret = getattr(settings, f"{name}_client_secret")
            self._credentials[name] = (client_id, secret.get_secret_value())

    def providers(self) -> list[OAuthProviderName]:
        return list(self._credentials)

    def is_on(self, provider: str) -> bool:
        return provider in self._credentials

    def _client(self, provider: OAuthProviderName) -> AsyncOAuth2Client:
        client_id, secret = self._credentials[provider]
        return AsyncOAuth2Client(
            client_id=client_id,
            client_secret=secret,
            redirect_uri=f"{self._api_base}/v1/auth/oauth/{provider}/callback",
            scope=_ENDPOINTS[provider].scope,
            code_challenge_method="S256",
            token_endpoint_auth_method="client_secret_post",  # noqa: S106
            transport=self._transport,
            timeout=_TIMEOUT_SECONDS,
            headers={"Accept": "application/json", "User-Agent": "synapse"},
        )

    async def start(
        self, provider: OAuthProviderName, link_user_id: UUID | None
    ) -> tuple[str, str]:
        """The URL to send the browser to, and the state to put in the browser's cookie."""
        state = secrets.token_urlsafe(32)
        verifier = generate_token(48)
        async with self._client(provider) as client:
            url, _ = client.create_authorization_url(
                _ENDPOINTS[provider].authorize, state=state, code_verifier=verifier
            )
        flow = {
            "provider": provider,
            "verifier": verifier,
            "link_user_id": None if link_user_id is None else str(link_user_id),
        }
        await self._redis.set(_key(state), json.dumps(flow), ex=STATE_TTL_SECONDS)
        return str(url), state

    async def finish(
        self, provider: OAuthProviderName, *, code: str, state: str
    ) -> tuple[Profile, Flow]:
        """Consume the state, trade the code for a token and read the profile.

        Raises `OAuthError` when the state is unknown, used, expired or from another provider, or
        when the provider refuses or answers something unusable.
        """
        flow = await self._take(provider, state)
        try:
            async with self._client(provider) as client:
                await client.fetch_token(
                    _ENDPOINTS[provider].token, code=code, code_verifier=flow.verifier
                )
                if provider == "github":
                    profile = await self._github(client)
                else:
                    profile = await self._google(client)
        except Exception as failure:  # a provider answer may quote secrets; keep none of it
            # Only the kind of failure (a class name) is kept, so an operator can tell a refused
            # code from a timeout.
            log.warning("oauth_exchange_failed", provider=provider, error=type(failure).__name__)
            error = OAuthError()
        else:
            return profile, flow
        raise error

    async def _take(self, provider: OAuthProviderName, state: str) -> Flow:
        raw = await self._redis.getdel(_key(state))
        if raw is None:
            raise OAuthError
        try:
            data = json.loads(raw)
            link = data["link_user_id"]
            flow = Flow(data["provider"], data["verifier"], None if link is None else UUID(link))
        except (ValueError, KeyError, TypeError):
            raise OAuthError from None
        if flow.provider != provider:
            raise OAuthError
        return flow

    async def _github(self, client: AsyncOAuth2Client) -> Profile:
        user = await _json(client, _GITHUB_USER)
        emails = await _json(client, _GITHUB_EMAILS)
        if not isinstance(emails, list) or not isinstance(user, dict):
            raise OAuthError
        picked = pick_github_email([e for e in emails if isinstance(e, dict)])
        if picked is None or user.get("id") is None:
            raise OAuthError
        return Profile(subject=str(user["id"]), email=picked[0], email_verified=picked[1])

    async def _google(self, client: AsyncOAuth2Client) -> Profile:
        info = await _json(client, _GOOGLE_USERINFO)
        if not isinstance(info, dict):
            raise OAuthError
        subject, email = info.get("sub"), info.get("email")
        if not isinstance(subject, str) or not subject or not isinstance(email, str) or not email:
            raise OAuthError
        verified = _truthy(info.get("email_verified"))
        return Profile(subject=subject, email=email, email_verified=verified)


async def _json(client: AsyncOAuth2Client, url: str) -> Any:
    response = await client.get(url)
    if response.status_code != 200:
        raise OAuthError
    return response.json()


def _key(state: str) -> str:
    return _STATE_KEY + hashlib.sha256(state.encode("utf-8")).hexdigest()
