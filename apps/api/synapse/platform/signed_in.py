"""The check a long-lived response runs while it streams: is the caller still signed in?

A stream authenticates once, when it opens. Each stream that can outlive its request calls this
check between reads, so a session that is revoked (signed out, password reset, account deletion)
or idle ends the stream at once rather than when the work behind it finishes. The HTTP edge builds
the check from the caller's session; the streams only call it.
"""

from collections.abc import Awaitable, Callable

SignedInCheck = Callable[[], Awaitable[bool]]
