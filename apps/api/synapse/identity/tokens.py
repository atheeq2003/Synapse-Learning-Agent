"""Random tokens: 32 random bytes sent as base64url; only their SHA-256 is stored.

Used for emailed links and for session cookies. A session's CSRF value is derived from its
token, so it is bound to that session and needs no storage of its own.
"""

import base64
import hashlib
import secrets
from typing import Final

TOKEN_BYTES: Final = 32


def new_token() -> str:
    return secrets.token_urlsafe(TOKEN_BYTES)


def hash_token(token: str) -> bytes:
    return hashlib.sha256(token.encode("utf-8")).digest()


def csrf_value(session_token: str) -> str:
    """`base64url(SHA-256("csrf:" + token))`, unpadded: the session's double-submit value."""
    digest = hashlib.sha256(b"csrf:" + session_token.encode("utf-8")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
