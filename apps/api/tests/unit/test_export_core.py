"""Export archives: the pure rules, the request signing, the local store and the settings that
name the store. Nothing here touches a database."""

import asyncio
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID

import pytest

from synapse.memory.core import exports as rules
from synapse.memory.core.registry import ENTRIES
from synapse.memory.core.sigv4 import presign_path
from synapse.memory.storage import LocalStore, S3Store, build_store
from synapse.platform.settings import Settings, SettingsError, load_settings

NOW = datetime(2026, 12, 8, 9, 37, 12, tzinfo=UTC)
ID = UUID("0f3c1a2b-1111-4222-8333-444455556666")


def test_every_exported_registry_name_is_an_archive_section() -> None:
    names = {entry.export for entry in ENTRIES if entry.export is not None}
    assert names <= set(rules.ARCHIVE_SECTIONS)
    assert names  # the registry does export something


def test_the_storage_key_names_the_export_and_nothing_else() -> None:
    assert rules.storage_key(ID) == "0f3c1a2b-1111-4222-8333-444455556666.json"


def test_retries_wait_then_give_up() -> None:
    assert [rules.retry_countdown(n) for n in range(1, 5)] == [5, 15, 45, 135]
    assert rules.retry_countdown(5) is None
    assert rules.retry_countdown(0) is None


def test_an_archive_lives_for_24_hours_after_it_is_ready() -> None:
    expires = rules.expires_at(NOW)
    assert expires - NOW == timedelta(hours=24)
    assert not rules.is_expired(expires, expires - timedelta(seconds=1))
    assert rules.is_expired(expires, expires)


def test_the_archive_names_its_version_and_every_section_and_nothing_more() -> None:
    sections: dict[str, list[dict[str, object]]] = {name: [] for name in rules.ARCHIVE_SECTIONS}
    document = json.loads(rules.build_archive(sections, NOW))
    assert document["export_version"] == rules.EXPORT_VERSION == 1
    assert document["generated_at"] == NOW.isoformat()
    assert sorted(document["sections"]) == sorted(rules.ARCHIVE_SECTIONS)


def test_an_archive_with_a_missing_or_extra_section_is_refused() -> None:
    complete: dict[str, list[dict[str, object]]] = {name: [] for name in rules.ARCHIVE_SECTIONS}
    partial = {k: v for k, v in complete.items() if k != "topics"}
    with pytest.raises(ValueError, match="missing"):
        rules.build_archive(partial, NOW)
    with pytest.raises(ValueError, match="extra"):
        rules.build_archive({**complete, "llm_debug": []}, NOW)


def test_a_link_is_valid_only_with_its_signature_and_before_its_time() -> None:
    secret = b"a-link-secret-of-at-least-32-characters"
    key = rules.storage_key(ID)
    expires = int(NOW.timestamp()) + rules.LINK_SECONDS
    signature = rules.link_signature(secret, key, expires)
    now_epoch = int(NOW.timestamp())
    assert rules.link_valid(secret, key, expires, signature, now_epoch)
    assert not rules.link_valid(secret, key, expires, signature, expires)  # the time is up
    assert not rules.link_valid(secret, key, expires + 60, signature, now_epoch)  # changed time
    assert not rules.link_valid(
        secret, rules.storage_key(UUID(int=1)), expires, signature, now_epoch
    )
    assert not rules.link_valid(
        b"another-secret-that-is-long-enough-000", key, expires, signature, now_epoch
    )


def test_request_signing_matches_the_reference_signer() -> None:
    # The same request signed by botocore's S3 query signer at the same instant (fixed here).
    signed = presign_path(
        method="PUT",
        host="synapse-exports.s3.us-east-1.amazonaws.com",
        path=f"/{rules.storage_key(ID)}",
        access_key="AKIDEXAMPLE",
        secret_key="secretKEYexample/xyz+abc",  # noqa: S106 (a documented test key)
        region="eu-west-2",
        expires_seconds=300,
        now=NOW,
    )
    assert "X-Amz-Date=20261208T093712Z" in signed
    assert "X-Amz-Expires=300" in signed
    assert signed.endswith(
        "X-Amz-Signature=191ce850aef14f3165c244d40f14ab67286776a965bdda0ce624e90bcbcc5cbe"
    )


def test_a_local_link_serves_its_file_only_with_a_valid_signature(tmp_path: Path) -> None:
    store = LocalStore(tmp_path, base_url="https://api.test", secret=b"x" * 32)
    key = rules.storage_key(ID)
    asyncio.run(store.put(key, b"{}", now=NOW))
    url = store.download_url(key, now=NOW)
    assert url.startswith(f"https://api.test/v1/exports/files/{key}?expires=")
    query = dict(part.split("=", 1) for part in url.split("?", 1)[1].split("&"))
    expires, signature = int(query["expires"]), query["sig"]
    assert store.file_for_link(key, expires, signature, now=NOW) == tmp_path / key
    later = NOW + timedelta(minutes=6)
    assert store.file_for_link(key, expires, signature, now=later) is None  # past five minutes
    assert store.file_for_link(key, expires, "0" * 64, now=NOW) is None  # forged
    assert store.file_for_link("../secret.json", expires, signature, now=NOW) is None  # not a key


def test_a_local_store_deletes_a_file_once_and_again_is_nothing(tmp_path: Path) -> None:
    store = LocalStore(tmp_path, base_url="https://api.test", secret=b"x" * 32)
    key = rules.storage_key(ID)
    asyncio.run(store.put(key, b"{}", now=NOW))
    asyncio.run(store.delete(key, now=NOW))
    asyncio.run(store.delete(key, now=NOW))  # already gone is not an error
    assert not (tmp_path / key).exists()


def test_the_s3_store_signs_its_download_link_for_five_minutes() -> None:
    store = S3Store(
        endpoint="https://s3.eu-west-2.amazonaws.com",
        bucket="synapse-exports",
        region="eu-west-2",
        access_key="AKIDEXAMPLE",
        secret_key="secretKEYexample/xyz+abc",  # noqa: S106 (a documented test key)
    )
    url = store.download_url(rules.storage_key(ID), now=NOW)
    assert url.startswith(
        "https://s3.eu-west-2.amazonaws.com/synapse-exports/0f3c1a2b-1111-4222-8333-444455556666.json?"
    )
    assert "X-Amz-Expires=300" in url


def test_the_local_store_needs_a_link_secret(env: pytest.MonkeyPatch) -> None:
    env.delenv("EXPORT_LINK_SECRET")
    with pytest.raises(SettingsError, match="EXPORT_LINK_SECRET"):
        load_settings()


def test_the_link_secret_must_be_long_enough(env: pytest.MonkeyPatch) -> None:
    env.setenv("EXPORT_LINK_SECRET", "too-short")
    with pytest.raises(SettingsError, match="EXPORT_LINK_SECRET"):
        load_settings()


def test_the_s3_store_needs_its_bucket_and_keys(env: pytest.MonkeyPatch) -> None:
    env.setenv("EXPORT_STORE", "s3")
    env.delenv("EXPORT_LINK_SECRET")
    with pytest.raises(SettingsError, match="S3_BUCKET"):
        load_settings()
    env.setenv("S3_BUCKET", "synapse-exports")
    env.setenv("S3_ACCESS_KEY_ID", "AKIDEXAMPLE")
    env.setenv("S3_SECRET_ACCESS_KEY", "secretKEYexample/xyz+abc")
    settings = load_settings()
    assert settings.export_store == "s3"
    store = build_store(settings)
    assert isinstance(store, S3Store)


def test_the_local_store_is_built_from_the_settings(settings: Settings, tmp_path: Path) -> None:
    built = settings.model_copy(
        update={"export_local_dir": str(tmp_path), "api_base_url": "https://api.test"}
    )
    store = build_store(built)
    assert isinstance(store, LocalStore)
