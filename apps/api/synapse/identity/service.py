"""Service functions of the identity module. The caller owns the transaction.

Functions that take `uow` run under `user_tx` for the account they act on. Before sign-in the
caller does not know that account yet: `find_user_by_email` and `user_for_token` (the
pre-auth lookups, read only, an id and nothing else) tell it which `user_tx` to open. Functions
that send mail return the message; the caller sends it after the transaction commits.
"""

from datetime import datetime
from uuid import UUID

import structlog
from opentelemetry import trace

from synapse.errors import NotFoundError
from synapse.identity import mail, repository
from synapse.identity.core import emails, passwords_policy
from synapse.identity.core import tokens as token_rules
from synapse.identity.core.tokens import TokenPurpose
from synapse.identity.errors import (
    EmailNotConfirmedError,
    TokenExpiredError,
    TokenInvalidError,
    TokenUsedError,
)
from synapse.identity.mail import Links
from synapse.identity.passwords import hash_password
from synapse.identity.repository import TokenRow
from synapse.identity.tokens import hash_token, new_token
from synapse.platform.db import Database, UnitOfWork
from synapse.platform.email import EmailMessage
from synapse.platform.ids import new_id
from synapse.platform.settings import InstanceFlags
from synapse.platform.telemetry import bind_user

log = structlog.get_logger("synapse.identity")
tracer = trace.get_tracer("synapse.identity")


# Pre-auth lookups: no unit of work exists yet.


async def find_user_by_email(database: Database, email: str) -> UUID | None:
    with tracer.start_as_current_span("identity.find_user_by_email"):
        return await repository.user_id_by_email(database, emails.normalize(email))


async def user_for_token(database: Database, token: str) -> UUID:
    """The account a token was made for; `TokenInvalidError` when no account has it."""
    with tracer.start_as_current_span("identity.user_for_token"):
        user_id = await repository.user_id_by_token(database, hash_token(token))
    if user_id is None:
        raise TokenInvalidError
    return user_id


# Under the account's own `user_tx`.


async def sign_up(
    uow: UnitOfWork, *, email: str, password: str, now: datetime, links: Links | None
) -> EmailMessage | None:
    """Create the account `uow` is scoped to (its id is chosen by the caller).

    An address that already has an account gets an email saying so and nothing else changes, so
    the caller answers the same either way. `links` is None when the instance sends no email:
    then no token is made and the account is confirmed at once, so turning email on later does
    not lock it out.
    """
    email = emails.normalize(email)
    if not emails.is_valid(email):
        raise ValueError("sign_up needs a valid email address")
    if not passwords_policy.is_allowed(password):
        raise ValueError("sign_up needs a password within the length bounds")
    with tracer.start_as_current_span("identity.sign_up"):
        # Hashed before the insert, so a taken address costs the same time as a new one.
        password_hash = await hash_password(password)
        user_id = uow.scope.user_id
        created = await repository.insert_user(
            uow.session, user_id=user_id, email=email, password_hash=password_hash, now=now
        )
        if not created:
            # No user_ref: the id chosen for this request belongs to no account.
            log.info("sign_up_email_taken")
            return None if links is None else mail.already_registered(email, links)
        bind_user(user_id)
        log.info("user_signed_up")
        if links is None:
            await repository.confirm_email(uow.session, user_id, now)
            return None
        token = await _issue_token(uow, "confirm_email", now)
        return mail.confirmation(email, links.confirm(token))


async def confirm_email(uow: UnitOfWork, *, token: str, now: datetime) -> None:
    with tracer.start_as_current_span("identity.confirm_email"):
        row = await _usable_token(uow, token, "confirm_email", now)
        await _use(uow, row, now)
        await repository.confirm_email(uow.session, uow.scope.user_id, now)
        log.info("email_confirmed")


async def resend_confirmation(
    uow: UnitOfWork, *, now: datetime, links: Links | None
) -> EmailMessage | None:
    """A new confirmation link (older ones stop working), unless already confirmed."""
    with tracer.start_as_current_span("identity.resend_confirmation"):
        user = await repository.get_user(uow.session, uow.scope.user_id)
        if user is None or links is None or user.email_confirmed_at is not None:
            return None
        bind_user(user.id)
        token = await _issue_token(uow, "confirm_email", now)
        log.info("confirmation_resent")
        return mail.confirmation(user.email, links.confirm(token))


async def request_password_reset(
    uow: UnitOfWork, *, now: datetime, links: Links | None
) -> EmailMessage | None:
    """A reset link (older ones stop working). Without email there is no way to send one."""
    with tracer.start_as_current_span("identity.request_password_reset"):
        user = await repository.get_user(uow.session, uow.scope.user_id)
        if user is None or links is None:
            return None
        bind_user(user.id)
        token = await _issue_token(uow, "reset_password", now)
        log.info("password_reset_requested")
        return mail.password_reset(user.email, links.reset_password(token))


async def reset_password(uow: UnitOfWork, *, token: str, new_password: str, now: datetime) -> None:
    # Once sign-in sessions exist, a reset must also revoke them.
    if not passwords_policy.is_allowed(new_password):
        raise ValueError("reset_password needs a password within the length bounds")
    with tracer.start_as_current_span("identity.reset_password"):
        row = await _usable_token(uow, token, "reset_password", now)
        password_hash = await hash_password(new_password)
        await _use(uow, row, now)
        await repository.set_password(uow.session, uow.scope.user_id, password_hash, now)
        # Following the emailed link proves control of the inbox, as a confirmation link does.
        await repository.confirm_email(uow.session, uow.scope.user_id, now)
        log.info("password_reset")


async def require_confirmed_email(uow: UnitOfWork, *, flags: InstanceFlags) -> None:
    """Raise `EmailNotConfirmedError` unless the account may act: confirmed, or the instance
    does not require confirmation."""
    with tracer.start_as_current_span("identity.require_confirmed_email"):
        if not flags.require_email_confirmation:
            return
        user = await repository.get_user(uow.session, uow.scope.user_id)
        if user is None:
            raise NotFoundError
        if user.email_confirmed_at is None:
            raise EmailNotConfirmedError


async def _issue_token(uow: UnitOfWork, purpose: TokenPurpose, now: datetime) -> str:
    user_id = uow.scope.user_id
    await repository.retire_tokens(uow.session, user_id, purpose, now)
    token = new_token()
    await repository.insert_token(
        uow.session,
        token_id=new_id(),
        user_id=user_id,
        purpose=purpose,
        digest=hash_token(token),
        expires_at=token_rules.expires_at(purpose, now),
        now=now,
    )
    return token


async def _usable_token(
    uow: UnitOfWork, token: str, purpose: TokenPurpose, now: datetime
) -> TokenRow:
    row = await repository.get_token(uow.session, hash_token(token))
    if row is None or row.purpose != purpose:
        raise TokenInvalidError
    bind_user(row.user_id)
    match token_rules.state(token_rules.TokenTimes(row.expires_at, row.used_at), now):
        case "used":
            raise TokenUsedError
        case "expired":
            raise TokenExpiredError
        case "valid":
            return row


async def _use(uow: UnitOfWork, row: TokenRow, now: datetime) -> None:
    # The row is locked by the UPDATE; a request that used it first leaves nothing to update.
    if not await repository.use_token(uow.session, row.id, now):
        raise TokenUsedError
