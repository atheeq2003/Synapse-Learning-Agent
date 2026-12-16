"""Sliding-window rate limits in Redis, with the values in `config/limits.yaml`.

Each attempt is added to a sorted set of timestamps under `syn:rl:<route>:<ip|account|user>:<hash>`;
the window is trimmed and the count judged by the pure `decide`. An attempt that is refused is
taken out again, so a client that keeps hammering a blocked route cannot keep itself blocked.
Only keyed hashes of the IP and the email are used as subjects.
"""

import math
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Final, Literal
from uuid import uuid4

import structlog
import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from redis.asyncio import Redis
from redis.exceptions import RedisError

from synapse.errors import RateLimitedError

DEFAULT_FILE: Final = Path(__file__).resolve().parents[4] / "config" / "limits.yaml"
ROUTES: Final = (
    "health",
    "instance",
    "sign_in",
    "demo",
    "sign_up",
    "password_reset",
    "confirm_resend",
    "confirm_email",
    "password_reset_confirm",
    "oauth_start",
    "oauth_callback",
    "status",
    "unsubscribe",
    "read",
    "write",
    "topics",
    "answers",
    "tutor",
    "ratings",
    "map_stream",
    "extensions",
    "agent_run",
    "agent_stream",
    "agent_cancel",
    "plan",
    "export",
    "memory_reset",
    "account_deletion",
)
# Routes that also count attempts per account: their rule must be in the file.
ACCOUNT_ROUTES: Final = ("sign_in", "password_reset", "confirm_resend")
# Routes a signed-in caller reaches: their rule must also have a `user` rule (per signed-in user).
USER_ROUTES: Final = (
    "read",
    "write",
    "topics",
    "answers",
    "tutor",
    "ratings",
    "map_stream",
    "extensions",
    "agent_run",
    "agent_stream",
    "agent_cancel",
    "plan",
    "export",
    "memory_reset",
    "account_deletion",
)

log = structlog.get_logger("synapse.platform")


class LimitsError(Exception):
    """The limits file is missing, unreadable or wrong. The message names the problem."""


class Rule(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    limit: int = Field(gt=0)
    window_seconds: int = Field(gt=0)


class RouteLimits(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    ip: Rule
    account: Rule | None = None
    user: Rule | None = None


Limits = dict[str, RouteLimits]


def load_limits(path: Path | str | None = None) -> Limits:
    """Read and check the limits file: every route in `ROUTES` has an `ip` rule, none unknown."""
    target = Path(path) if path else DEFAULT_FILE
    try:
        raw = yaml.safe_load(target.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as error:
        raise LimitsError(
            f"Cannot read the limits file {target.name}: {type(error).__name__}"
        ) from None
    if not isinstance(raw, dict):
        raise LimitsError(f"The limits file {target.name} must map route names to rules")
    unknown = sorted(set(map(str, raw)) - set(ROUTES))
    missing = [name for name in ROUTES if name not in raw]
    if unknown or missing:
        raise LimitsError(
            f"The limits file {target.name} has unknown routes {unknown} and misses {missing}"
        )
    limits: Limits = {}
    for name in ROUTES:
        try:
            limits[name] = RouteLimits.model_validate(raw[name])
        except ValidationError as error:
            places = sorted(".".join([name, *map(str, item["loc"])]) for item in error.errors())
            raise LimitsError(
                f"Invalid values in the limits file {target.name}: {places}"
            ) from None
    lacking = [name for name in ACCOUNT_ROUTES if limits[name].account is None]
    if lacking:
        raise LimitsError(f"The limits file {target.name} misses the account rule for {lacking}")
    lacking = [name for name in USER_ROUTES if limits[name].user is None]
    if lacking:
        raise LimitsError(f"The limits file {target.name} misses the user rule for {lacking}")
    return limits


@dataclass(frozen=True, slots=True)
class Decision:
    allowed: bool
    retry_after: int = 0


def decide(hits: Sequence[float], now: float, limit: int, window: float) -> Decision:
    """Judge the newest attempt. `hits` are the timestamps in the set, the new attempt included.

    Allowed while no more than `limit` attempts fall inside the window. Refused otherwise, with
    the whole seconds (at least 1) until enough old attempts have left the window.
    """
    inside = sorted(hit for hit in hits if hit > now - window)
    excess = len(inside) - limit
    if excess <= 0:
        return Decision(True)
    # The refused attempt will be removed, so `excess` older ones must expire; the last of them
    # is at index `excess - 1`.
    frees_at = inside[excess - 1] + window
    return Decision(False, max(1, math.ceil(frees_at - now)))


class RateLimiter:
    def __init__(self, redis: Redis, limits: Limits) -> None:
        self._redis = redis
        self._limits = limits

    async def hit(
        self, route: str, kind: Literal["ip", "account", "user"], subject: str, now: float
    ) -> None:
        """Count one attempt; raise `RateLimitedError` when it is over the route's rule.

        When Redis cannot be reached the attempt goes through (and is logged): `/readyz` already
        takes an instance without Redis out of service.
        """
        rules = self._limits[route]
        rule = {"ip": rules.ip, "account": rules.account, "user": rules.user}[kind]
        if rule is None:
            return
        key = f"syn:rl:{route}:{kind}:{subject}"
        member = f"{now!r}:{uuid4().hex}"
        try:
            async with self._redis.pipeline(transaction=True) as pipe:
                pipe.zremrangebyscore(key, "-inf", now - rule.window_seconds)
                pipe.zadd(key, {member: now})
                pipe.zrange(key, 0, -1, withscores=True)
                pipe.expire(key, rule.window_seconds + 1)
                results = await pipe.execute()
            decision = decide(
                [score for _, score in results[2]], now, rule.limit, rule.window_seconds
            )
            if not decision.allowed:
                await self._redis.zrem(key, member)
        except (RedisError, OSError):
            log.warning("rate_limit_unavailable", route=route)
            return
        if not decision.allowed:
            log.info("rate_limited", route=route)
            raise RateLimitedError(decision.retry_after)
