import base64
import hashlib
import hmac
from typing import Any

import pytest

from synapse.platform import roles

SALT = bytes(range(16))


def expected_verifier(prepared: str, salt: bytes = SALT) -> str:
    salted = hashlib.pbkdf2_hmac("sha256", prepared.encode(), salt, 4096)
    stored = hashlib.sha256(hmac.digest(salted, b"Client Key", "sha256")).digest()
    server = hmac.digest(salted, b"Server Key", "sha256")
    b64 = base64.b64encode
    return f"SCRAM-SHA-256$4096:{b64(salt).decode()}${b64(stored).decode()}:{b64(server).decode()}"


def test_verifier_has_the_postgres_format() -> None:
    assert roles.scram_verifier("pencil", SALT) == expected_verifier("pencil")


def test_verifier_uses_a_fresh_salt_each_time() -> None:
    assert roles.scram_verifier("pencil") != roles.scram_verifier("pencil")


@pytest.mark.parametrize(
    ("password", "prepared"),
    [
        ("plain ascii 'pw' $1 \t", "plain ascii 'pw' $1 \t"),  # ASCII is used as it is.
        ("pä\u00a0ss", "pä ss"),  # A non-ASCII space maps to a space.
        ("pa\u00adssé", "passé"),  # A soft hyphen maps to nothing.
        ("\u2168", "IX"),  # NFKC: roman numeral nine.
        ("é\u0000x", "é\u0000x"),  # A prohibited character: the password is kept as it is.
        ("\u05d0a", "\u05d0a"),  # Mixed right-to-left and left-to-right: kept as it is.
    ],
)
def test_password_is_prepared_like_postgres(password: str, prepared: str) -> None:
    assert roles.scram_verifier(password, SALT) == expected_verifier(prepared)


class RecordingConnection:
    def __init__(self) -> None:
        self.seen: list[str] = []

    async def scalar(self, statement: Any, params: dict[str, str]) -> Any:
        self.seen.append(str(params))
        if "password" in params:
            return f"ALTER ROLE x PASSWORD '{params['password']}'"
        return False

    async def exec_driver_sql(self, statement: str) -> None:
        self.seen.append(statement)


@pytest.mark.anyio
async def test_plaintext_password_is_never_sent() -> None:
    connection = RecordingConnection()
    login = roles.RoleLogin(name=roles.APP_ROLE, password="canary-plaintext")  # noqa: S106
    await roles._upsert_role(connection, login)  # type: ignore[arg-type]
    assert connection.seen
    assert not any("canary-plaintext" in sent for sent in connection.seen)
    assert "SCRAM-SHA-256$4096:" in connection.seen[-1]


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"
