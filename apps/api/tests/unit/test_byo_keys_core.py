"""Learner-key rules: the cipher envelope, key versions, plausibility and what the API shows."""

import base64
from dataclasses import replace

import pytest

from synapse.byo_keys.cipher import KeyCipher
from synapse.byo_keys.core import rules
from synapse.byo_keys.core.seal import (
    CURRENT_VERSION,
    KEY_BYTES,
    NONCE_BYTES,
    KeyUnreadableError,
    KeyVersionUnknownError,
    Sealed,
    open_sealed,
    seal,
)
from synapse.platform.settings import SettingsError, load_settings

# Obvious fakes: 32 bytes of key material and a made-up provider key.
MASTER = b"0123456789abcdef0123456789abcdef"
OTHER_MASTER = b"fedcba9876543210fedcba9876543210"
FAKE_KEY = "sk-ant-fake-round-trip-key-0000000000"  # gitleaks:allow (fake test key)
AAD = rules.associated_data("00000000-0000-7000-8000-000000000001", "anthropic")
OTHER_AAD = rules.associated_data("00000000-0000-7000-8000-000000000002", "anthropic")


def _seal(version: int = CURRENT_VERSION, key: bytes = MASTER, aad: bytes = AAD) -> Sealed:
    return seal(FAKE_KEY, key=key, version=version, nonce=b"n" * NONCE_BYTES, aad=aad)


def test_the_master_key_is_32_bytes() -> None:
    assert len(MASTER) == KEY_BYTES


def test_a_sealed_key_opens_to_the_same_text() -> None:
    sealed = _seal()
    assert open_sealed(sealed, keys={CURRENT_VERSION: MASTER}, aad=AAD) == FAKE_KEY


def test_the_ciphertext_does_not_contain_the_key() -> None:
    assert FAKE_KEY.encode() not in _seal().ciphertext


def test_a_wrong_key_version_fails_clearly() -> None:
    sealed = _seal(version=2)
    with pytest.raises(KeyVersionUnknownError, match="version 2 is not configured"):
        open_sealed(sealed, keys={CURRENT_VERSION: MASTER}, aad=AAD)


def test_a_wrong_master_key_fails_as_unreadable() -> None:
    with pytest.raises(KeyUnreadableError):
        open_sealed(_seal(), keys={CURRENT_VERSION: OTHER_MASTER}, aad=AAD)


def test_a_row_copied_to_another_learner_does_not_open() -> None:
    with pytest.raises(KeyUnreadableError):
        open_sealed(_seal(), keys={CURRENT_VERSION: MASTER}, aad=OTHER_AAD)


def test_altered_ciphertext_does_not_open() -> None:
    sealed = _seal()
    tampered = replace(sealed, ciphertext=bytes([sealed.ciphertext[0] ^ 1]) + sealed.ciphertext[1:])
    with pytest.raises(KeyUnreadableError):
        open_sealed(tampered, keys={CURRENT_VERSION: MASTER}, aad=AAD)


def test_seal_rejects_a_key_or_nonce_of_the_wrong_size() -> None:
    with pytest.raises(ValueError, match="32 bytes"):
        seal(FAKE_KEY, key=b"short", version=1, nonce=b"n" * NONCE_BYTES, aad=AAD)
    with pytest.raises(ValueError, match="12 bytes"):
        seal(FAKE_KEY, key=MASTER, version=1, nonce=b"n", aad=AAD)


def test_the_cipher_round_trips_and_never_reuses_a_nonce() -> None:
    cipher = KeyCipher(MASTER)
    first = cipher.seal(FAKE_KEY, AAD)
    second = cipher.seal(FAKE_KEY, AAD)
    assert first.nonce != second.nonce
    assert first.ciphertext != second.ciphertext
    assert cipher.open(first, AAD) == FAKE_KEY


def test_plausible_keys_are_one_printable_run_of_sensible_length() -> None:
    assert rules.is_plausible(FAKE_KEY)
    assert rules.is_plausible(f"  {FAKE_KEY}  ")
    assert not rules.is_plausible("short")
    assert not rules.is_plausible(FAKE_KEY + " with a space in it")
    assert not rules.is_plausible("x" * (rules.MAX_LENGTH + 1))


def test_only_the_last_four_characters_are_shown() -> None:
    assert rules.last_four(f"  {FAKE_KEY}  ") == "0000"
    assert FAKE_KEY[:-4] not in rules.last_four(FAKE_KEY)


def test_the_associated_data_binds_learner_and_provider() -> None:
    assert AAD != OTHER_AAD
    assert rules.associated_data("00000000-0000-7000-8000-000000000001", "other") != AAD


def test_the_key_encryption_key_setting_must_be_32_random_bytes(env: pytest.MonkeyPatch) -> None:
    good = base64.b64encode(MASTER).decode()
    env.setenv("KEY_ENCRYPTION_KEY", good)
    assert load_settings().key_encryption_key is not None
    env.setenv("KEY_ENCRYPTION_KEY", base64.b64encode(b"too short").decode())
    with pytest.raises(SettingsError, match="KEY_ENCRYPTION_KEY"):
        load_settings()
    env.setenv("KEY_ENCRYPTION_KEY", "not base64 at all!")
    with pytest.raises(SettingsError, match="KEY_ENCRYPTION_KEY"):
        load_settings()
