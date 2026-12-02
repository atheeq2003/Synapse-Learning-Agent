"""OAuth settings and the parts of the provider client that need no network."""

import json
from typing import Any

import httpx2
import pytest

from synapse.platform.oauth import OAuthClient, OAuthError, Profile, pick_github_email
from synapse.platform.settings import SettingsError, load_settings

SECRET = "super-secret-value"
API = "https://api.synapse.test"


def entry(email: str, *, primary: bool = False, verified: bool = False) -> dict[str, Any]:
    return {"email": email, "primary": primary, "verified": verified}


@pytest.mark.parametrize(
    ("entries", "expected"),
    [
        ([], None),
        ([{"primary": True, "verified": True}], None),  # no address
        ([{"email": "", "primary": True, "verified": True}], None),
        ([entry("a@x.test", verified=True), entry("b@x.test")], ("a@x.test", True)),
        (
            [entry("a@x.test", verified=True), entry("b@x.test", primary=True, verified=True)],
            ("b@x.test", True),
        ),
        (
            [entry("a@x.test", verified=True), entry("b@x.test", primary=True)],
            ("a@x.test", True),
        ),
        ([entry("a@x.test"), entry("b@x.test", primary=True)], ("b@x.test", False)),
        ([entry("a@x.test")], None),  # neither primary nor verified: not usable
        ([{"email": "a@x.test", "primary": "yes", "verified": "true"}], None),  # not booleans
    ],
)
def test_github_email_choice(
    entries: list[dict[str, Any]], expected: tuple[str, bool] | None
) -> None:
    assert pick_github_email(entries) == expected


def test_no_provider_is_on_without_credentials(env: pytest.MonkeyPatch) -> None:
    settings = load_settings()
    assert settings.oauth_providers() == []
    assert settings.api_base_url is None
    assert OAuthClient(settings, redis=None).providers() == []  # type: ignore[arg-type]


def test_providers_are_on_when_id_and_secret_are_set(env: pytest.MonkeyPatch) -> None:
    env.setenv("API_BASE_URL", API + "/")
    env.setenv("GOOGLE_CLIENT_ID", "g-id")
    env.setenv("GOOGLE_CLIENT_SECRET", SECRET)
    settings = load_settings()
    assert settings.oauth_providers() == ["google"]
    assert settings.api_base_url == API  # trailing slash dropped
    env.setenv("GITHUB_CLIENT_ID", "h-id")
    env.setenv("GITHUB_CLIENT_SECRET", SECRET)
    client = OAuthClient(load_settings(), redis=None)  # type: ignore[arg-type]
    assert client.providers() == ["github", "google"]
    assert client.is_on("github")
    assert not client.is_on("gitlab")


@pytest.mark.parametrize("blank", ["", "  "])
def test_blank_credentials_count_as_unset(env: pytest.MonkeyPatch, blank: str) -> None:
    for name in ("GITHUB_CLIENT_ID", "GITHUB_CLIENT_SECRET", "API_BASE_URL"):
        env.setenv(name, blank)
    assert load_settings().oauth_providers() == []


@pytest.mark.parametrize("provider", ["GITHUB", "GOOGLE"])
@pytest.mark.parametrize("present", ["CLIENT_ID", "CLIENT_SECRET"])
def test_an_id_without_its_secret_or_the_reverse_is_named(
    env: pytest.MonkeyPatch, provider: str, present: str
) -> None:
    env.setenv("API_BASE_URL", API)
    env.setenv(f"{provider}_{present}", SECRET)
    with pytest.raises(SettingsError) as caught:
        load_settings()
    assert str(caught.value) == (
        f"Cannot start: invalid settings: {provider}_CLIENT_SECRET "
        "(set together with the client id). See .env.example."
    )
    assert SECRET not in str(caught.value)


def test_a_provider_without_api_base_url_names_it(env: pytest.MonkeyPatch) -> None:
    env.setenv("GITHUB_CLIENT_ID", "h-id")
    env.setenv("GITHUB_CLIENT_SECRET", SECRET)
    with pytest.raises(SettingsError) as caught:
        load_settings()
    assert str(caught.value) == (
        "Cannot start: missing required settings: API_BASE_URL "
        "(needed when an OAuth provider is on). See .env.example."
    )


@pytest.mark.parametrize("url", ["api.synapse.test", "ftp://api.synapse.test", "https://a/?x=1"])
def test_api_base_url_must_be_a_plain_http_url(env: pytest.MonkeyPatch, url: str) -> None:
    env.setenv("API_BASE_URL", url)
    with pytest.raises(SettingsError) as caught:
        load_settings()
    assert str(caught.value) == "Cannot start: invalid settings: API_BASE_URL. See .env.example."


def test_the_client_secret_is_never_in_the_settings_text(env: pytest.MonkeyPatch) -> None:
    env.setenv("API_BASE_URL", API)
    env.setenv("GITHUB_CLIENT_ID", "h-id")
    env.setenv("GITHUB_CLIENT_SECRET", SECRET)
    settings = load_settings()
    assert SECRET not in repr(settings)
    assert SECRET not in str(settings)


class MemoryRedis:
    """Just the two calls the client makes."""

    def __init__(self) -> None:
        self.values: dict[str, str] = {}

    async def set(self, name: str, value: str, *, ex: int) -> None:
        self.values[name] = value

    async def getdel(self, name: str) -> bytes | None:
        value = self.values.pop(name, None)
        return None if value is None else value.encode()


def google_client(
    env: pytest.MonkeyPatch, userinfo: Any, *, status: int = 200
) -> tuple[OAuthClient, MemoryRedis]:
    env.setenv("API_BASE_URL", API)
    env.setenv("GOOGLE_CLIENT_ID", "g-id")
    env.setenv("GOOGLE_CLIENT_SECRET", SECRET)

    def handle(request: httpx2.Request) -> httpx2.Response:
        if request.url.path == "/token":
            return httpx2.Response(200, json={"access_token": "t", "token_type": "bearer"})
        return httpx2.Response(status, json=userinfo)

    redis = MemoryRedis()
    client = OAuthClient(load_settings(), redis, transport=httpx2.MockTransport(handle))  # type: ignore[arg-type]
    return client, redis


async def finish(client: OAuthClient) -> Profile:
    _, state = await client.start("google", None)
    profile, _ = await client.finish("google", code="c", state=state)
    return profile


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("claim", "expected"),
    [(True, True), ("true", True), (False, False), ("false", False), (None, False)],
)
async def test_google_email_verified_is_read_strictly(
    env: pytest.MonkeyPatch, claim: Any, expected: bool
) -> None:
    info = {"sub": "123", "email": "a@x.test", "email_verified": claim}
    client, _ = google_client(env, info)
    assert await finish(client) == Profile("123", "a@x.test", expected)


@pytest.mark.anyio
@pytest.mark.parametrize(
    "info",
    [
        {"email": "a@x.test"},  # no subject
        {"sub": "", "email": "a@x.test"},
        {"sub": 5, "email": "a@x.test"},
        {"sub": "1"},  # no email
        {"sub": "1", "email": ""},
        ["not", "an", "object"],
    ],
)
async def test_an_unusable_profile_is_an_oauth_error(env: pytest.MonkeyPatch, info: Any) -> None:
    client, _ = google_client(env, info)
    with pytest.raises(OAuthError):
        await finish(client)


@pytest.mark.anyio
async def test_a_provider_error_status_is_an_oauth_error(env: pytest.MonkeyPatch) -> None:
    client, _ = google_client(env, {"error": "invalid_token"}, status=401)
    with pytest.raises(OAuthError):
        await finish(client)


@pytest.mark.anyio
async def test_a_state_is_consumed_even_when_the_exchange_fails(env: pytest.MonkeyPatch) -> None:
    client, redis = google_client(env, {}, status=500)
    _, state = await client.start("google", None)
    with pytest.raises(OAuthError):
        await client.finish("google", code="c", state=state)
    assert redis.values == {}
    with pytest.raises(OAuthError):
        await client.finish("google", code="c", state=state)


@pytest.mark.anyio
@pytest.mark.parametrize(
    "stored",
    ["not json", "{}", json.dumps({"provider": "google", "verifier": "v", "link_user_id": "no"})],
)
async def test_a_damaged_state_entry_is_an_oauth_error(
    env: pytest.MonkeyPatch, stored: str
) -> None:
    client, redis = google_client(env, {})
    _, state = await client.start("google", None)
    (key,) = redis.values
    redis.values[key] = stored
    with pytest.raises(OAuthError):
        await client.finish("google", code="c", state=state)


@pytest.mark.anyio
async def test_a_state_started_for_one_provider_is_refused_for_another(
    env: pytest.MonkeyPatch,
) -> None:
    client, _ = google_client(env, {})
    _, state = await client.start("google", None)
    with pytest.raises(OAuthError):
        await client.finish("github", code="c", state=state)
