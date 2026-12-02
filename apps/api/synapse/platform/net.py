"""Who is calling: the client IP behind trusted proxies, and keyed hashes that stand in for it.

Only the hashes are ever stored or logged. They use `USER_REF_SECRET` with a label in front, so an
IP hash, an email hash and a `user_ref` can never be matched against each other.
"""

import hashlib
import hmac
from collections.abc import Sequence
from typing import Final

UNKNOWN: Final = "unknown"


def client_ip(peer: str | None, forwarded_for: Sequence[str], hops: int) -> str:
    """The client's address.

    With `hops` trusted proxies in front, each appends the address it saw to `X-Forwarded-For`,
    so the real client is the `hops`-th entry from the right; anything left of that is the
    client's own claim and is ignored. Fewer entries than hops, or an empty one, means the
    header is not what the proxies produce: use the socket peer.
    """
    fallback = peer or UNKNOWN
    if hops <= 0 or len(forwarded_for) < hops:
        return fallback
    entry = forwarded_for[-hops].strip()
    return entry or fallback


def split_forwarded(header: str | None) -> list[str]:
    """The entries of one or more `X-Forwarded-For` values, in order."""
    return [] if not header else header.split(",")


def keyed_hash(secret: bytes, label: str, value: str) -> str:
    """Hex HMAC-SHA256 of `label:value` under `secret`."""
    return hmac.new(secret, f"{label}:{value}".encode(), hashlib.sha256).hexdigest()
