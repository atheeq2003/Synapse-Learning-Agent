"""A learner's own LLM key on real Postgres: save, list and delete through the routes, the audit
events, the first-use event, a key that cannot be opened, and the switch that hides the routes.

The key is an obvious fake; nothing here calls a provider.
"""

import asyncio
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

import pytest

from synapse.byo_keys.cipher import KeyCipher
from synapse.byo_keys.port import LearnerKeys
from synapse.http.session import SESSION_COOKIE
from synapse.platform.db import Database
from synapse.platform.llm.errors import LlmKeyError
from tests.integration.conftest import Stack
from tests.integration.isolation import Harness, User, harness_client
from tests.integration.test_account_deletion import seeded_user
from tests.integration.test_identity import Api

pytestmark = pytest.mark.integration

FAKE_KEY = "sk-ant-fake-integration-key-0000000000"  # gitleaks:allow (fake test key)
TEST_MASTER = b"0123456789abcdef0123456789abcdef"  # matches LEARNER_KEY_SETTINGS


@pytest.fixture
def api(stack: Stack) -> Iterator[Api]:
    yield from harness_client(stack)


def save(api: Api, user: User, key: str = FAKE_KEY, idem: str | None = None) -> Any:
    return api.client.put(
        "/v1/llm-keys/anthropic",
        json={"api_key": key, "idempotency_key": idem or uuid4().hex},
        headers=user.headers(),
    )


def audit_count(api: Api, user: User, event: str) -> int:
    rows = api.owner(
        "SELECT count(*) AS n FROM audit_events WHERE actor_user_id = :u AND event_type = :e",
        u=user.id,
        e=event,
    )
    return int(rows[0].n)


def test_a_saved_key_is_listed_by_metadata_only(api: Api) -> None:
    user = Harness(api).user(confirm=True)
    response = save(api, user)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["provider"] == "anthropic"
    assert body["last_four"] == "0000"
    assert set(body) == {"provider", "last_four", "added_on"}

    listed = api.client.get("/v1/llm-keys", headers=user.headers())
    assert listed.status_code == 200
    assert [row["last_four"] for row in listed.json()] == ["0000"]
    for seen in (response, listed):
        assert FAKE_KEY not in seen.text


def test_the_stored_key_is_not_plain_text(api: Api) -> None:
    user = Harness(api).user(confirm=True)
    save(api, user)
    (row,) = api.owner("SELECT ciphertext, key_version FROM byo_keys WHERE user_id = :u", u=user.id)
    assert FAKE_KEY.encode() not in bytes(row.ciphertext)
    assert row.key_version == 1


def test_a_retry_with_the_same_idempotency_key_writes_nothing(api: Api) -> None:
    user = Harness(api).user(confirm=True)
    idem = uuid4().hex
    assert save(api, user, idem=idem).status_code == 200
    assert save(api, user, idem=idem).status_code == 200
    assert audit_count(api, user, "byo_key_saved") == 1


def test_a_request_id_reused_for_a_different_key_is_refused_and_stores_nothing(
    api: Api,
) -> None:
    user = Harness(api).user(confirm=True)
    idem = uuid4().hex
    assert save(api, user, idem=idem).status_code == 200
    other = "sk-ant-fake-other-key-1111111111"  # gitleaks:allow (fake test key)
    refused = save(api, user, key=other, idem=idem)
    assert refused.status_code == 409
    assert other not in refused.text and FAKE_KEY not in refused.text
    listed = api.client.get("/v1/llm-keys", headers=user.headers())
    assert [row["last_four"] for row in listed.json()] == ["0000"]


def test_each_save_is_audited_with_no_personal_data(api: Api) -> None:
    user = Harness(api).user(confirm=True)
    save(api, user)
    assert audit_count(api, user, "byo_key_saved") == 1
    (event,) = api.owner(
        "SELECT actor_kind, ip_hash FROM audit_events WHERE actor_user_id = :u"
        " AND event_type = 'byo_key_saved'",
        u=user.id,
    )
    assert event.actor_kind == "user"
    assert event.ip_hash is None


def test_a_short_key_is_refused_with_a_clear_problem(api: Api) -> None:
    user = Harness(api).user(confirm=True)
    response = save(api, user, key="too-short")
    assert response.status_code == 422
    assert response.json()["code"] == "byo_key_format"
    assert "too-short" not in response.text


def test_delete_removes_the_key_and_is_audited(api: Api) -> None:
    user = Harness(api).user(confirm=True)
    save(api, user)
    gone = api.client.delete("/v1/llm-keys/anthropic", headers=user.headers())
    assert gone.status_code == 204
    assert api.client.get("/v1/llm-keys", headers=user.headers()).json() == []
    assert api.client.delete("/v1/llm-keys/anthropic", headers=user.headers()).status_code == 404
    assert audit_count(api, user, "byo_key_deleted") == 1


def test_the_routes_need_the_csrf_header(api: Api) -> None:
    user = Harness(api).user(confirm=True)
    body = {"api_key": FAKE_KEY, "idempotency_key": uuid4().hex}
    cookie = {"Cookie": f"{SESSION_COOKIE}={user.token}"}
    response = api.client.put("/v1/llm-keys/anthropic", json=body, headers=cookie)
    assert response.status_code == 403
    assert response.json()["code"] == "csrf_failed"


def resolve_as(stack: Stack, user: User) -> str:
    """The gateway's lookup, run the way the worker runs it: its own database and event loop."""

    async def go() -> str:
        database = Database(stack.app_url)
        try:
            key = await LearnerKeys(database, KeyCipher(TEST_MASTER), _now).resolve(
                user.id, "anthropic"
            )
            assert key is not None
            return key.api_key.get_secret_value()
        finally:
            await database.engine.dispose()

    return asyncio.run(go())


def test_the_first_use_is_audited_once_and_a_broken_key_is_named(stack: Stack, api: Api) -> None:
    user = seeded_user(api)  # has a placeholder key row; replaced by a real save below
    save(api, user)
    assert resolve_as(stack, user) == FAKE_KEY
    assert resolve_as(stack, user) == FAKE_KEY
    assert audit_count(api, user, "byo_key_first_used") == 1

    api.owner("UPDATE byo_keys SET key_version = 2 WHERE user_id = :u", u=user.id)
    with pytest.raises(LlmKeyError) as caught:
        resolve_as(stack, user)
    assert caught.value.reason == "unreadable"
    assert FAKE_KEY not in str(caught.value)


def test_the_routes_are_hidden_when_learner_keys_are_off(stack: Stack) -> None:
    for api in harness_client(stack, feature_byo_keys="false"):
        user = Harness(api).user(confirm=True)
        assert api.client.get("/v1/instance").json()["flags"]["byo_keys"] is False
        assert api.client.get("/v1/llm-keys", headers=user.headers()).status_code == 404
        assert save(api, user).status_code == 404


def _now() -> datetime:
    return datetime.now(UTC)
