"""Service functions of the identity module. The caller owns the transaction.

Functions that take `uow` run under `user_tx` for the account they act on. Before sign-in the
caller does not know that account yet: `find_user_by_email`, `user_for_token` and
`user_for_session` (the pre-auth lookups, read only, an id and nothing else) tell it which
`user_tx` to open. Functions that send mail return the message; the caller sends it after the
transaction commits.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Final, NoReturn
from uuid import UUID

import structlog
from opentelemetry import trace
from sqlalchemy.ext.asyncio import AsyncSession

from synapse.audit import service as audit
from synapse.audit.service import Actor, EventType, Result
from synapse.errors import NotFoundError
from synapse.identity import mail, repository
from synapse.identity.core import demo as demo_rules
from synapse.identity.core import devices, emails, passwords_policy
from synapse.identity.core import sessions as session_rules
from synapse.identity.core import tokens as token_rules
from synapse.identity.core.tokens import TokenPurpose
from synapse.identity.errors import (
    AccountDeletingError,
    EmailNotConfirmedError,
    InvalidCredentialsError,
    OAuthAccountInUseError,
    OAuthEmailInUseError,
    OAuthFailedError,
    SessionIsCurrentError,
    TokenExpiredError,
    TokenInvalidError,
    TokenUsedError,
)
from synapse.identity.mail import Links
from synapse.identity.passwords import hash_password, verify_against_dummy, verify_password
from synapse.identity.repository import TokenRow, UserRow
from synapse.identity.tokens import hash_token, new_token
from synapse.platform.db import Database, UnitOfWork
from synapse.platform.email import EmailMessage
from synapse.platform.ids import new_id
from synapse.platform.settings import InstanceFlags
from synapse.platform.telemetry import bind_user

log = structlog.get_logger("synapse.identity")
tracer = trace.get_tracer("synapse.identity")

# Kept for the sessions page; cut so a huge header cannot bloat the table.
USER_AGENT_MAX_LENGTH: Final = 256


@dataclass(frozen=True, slots=True)
class Account:
    """What a signed-in user may see about their own account."""

    id: UUID
    email: str
    email_confirmed: bool
    created_at: datetime


@dataclass(frozen=True, slots=True)
class SignedIn:
    """A new session: `token` goes into the cookie and nowhere else."""

    token: str
    account: Account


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


async def user_for_session(database: Database, token: str) -> UUID | None:
    """The account a session token belongs to, or None. Revoked and idle sessions still
    answer; `authenticate` decides whether the session works."""
    with tracer.start_as_current_span("identity.user_for_session"):
        return await repository.user_id_by_session(database, hash_token(token))


async def user_for_oauth(database: Database, provider: str, subject: str) -> UUID | None:
    """The account a provider account is linked to, or None."""
    with tracer.start_as_current_span("identity.user_for_oauth"):
        return await repository.user_id_by_oauth(database, provider, subject)


async def reject_sign_in(password: str) -> NoReturn:
    """Sign-in with an address that has no account: as slow as a wrong password, same error."""
    with tracer.start_as_current_span("identity.sign_in"):
        await verify_against_dummy(password)
        log.info("sign_in_failed")
    raise InvalidCredentialsError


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
        # The demo's reserved address is never a sign-up's: it answers as taken, like any address.
        reserved = email == demo_rules.DEMO_EMAIL
        created = not reserved and await repository.insert_user(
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


async def reset_password(
    uow: UnitOfWork, *, token: str, new_password: str, now: datetime, ip_hash: str | None = None
) -> None:
    """Set the new password and sign the account out everywhere, so a thief's session ends."""
    if not passwords_policy.is_allowed(new_password):
        raise ValueError("reset_password needs a password within the length bounds")
    with tracer.start_as_current_span("identity.reset_password"):
        row = await _usable_token(uow, token, "reset_password", now)
        password_hash = await hash_password(new_password)
        await _use(uow, row, now)
        user = await repository.get_user(uow.session, uow.scope.user_id)
        # A provider account linked while the address was still unproven (an unverified provider
        # email) was never the owner's. Following the emailed link proves the inbox, so those links
        # go now; otherwise the provider could sign in again after the reset.
        if user is not None and user.email_confirmed_at is None:
            unlinked = await repository.delete_oauth_links(uow.session, uow.scope.user_id)
            log.info("oauth_links_removed", reason="unproven_address", count=unlinked)
        await repository.set_password(uow.session, uow.scope.user_id, password_hash, now)
        # Following the emailed link proves control of the inbox, as a confirmation link does.
        await repository.confirm_email(uow.session, uow.scope.user_id, now)
        revoked = await repository.revoke_user_sessions(uow.session, uow.scope.user_id, now)
        log.info("password_reset")
        log.info("session_revoked", reason="password_reset", count=revoked)
        await _audit(uow, EventType.PASSWORD_CHANGED, now, ip_hash)
        if revoked:
            await _audit(uow, EventType.SESSION_REVOKED, now, ip_hash)


async def reset_password_by_operator(uow: UnitOfWork, *, new_password: str, now: datetime) -> None:
    """Set a new password for the account `uow` is scoped to, from the operator's command line
    (for an instance with no email, where the owner cannot get a reset link).

    Every session of the account is signed out, and the action is audited as an operator action,
    which names no user and no email. The caller commits.
    """
    if not passwords_policy.is_allowed(new_password):
        raise ValueError("reset_password_by_operator needs a password within the length bounds")
    with tracer.start_as_current_span("identity.reset_password_by_operator"):
        password_hash = await hash_password(new_password)
        await repository.set_password(uow.session, uow.scope.user_id, password_hash, now)
        revoked = await repository.revoke_user_sessions(uow.session, uow.scope.user_id, now)
        log.info("password_reset_by_operator")
        log.info("session_revoked", reason="password_reset_by_operator", count=revoked)
        await audit.record(
            uow,
            EventType.PASSWORD_RESET_BY_OPERATOR,
            Actor.operator(),
            Result.SUCCESS,
            None,
            now=now,
        )


async def all_account_ids(session: AsyncSession) -> list[UUID]:
    """Every account id, for the restore step's re-deletion (the migrate role's session, which
    sees every account). Nothing else reads the whole table."""
    return await repository.all_user_ids(session)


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


async def sign_in(
    uow: UnitOfWork,
    *,
    password: str,
    user_agent: str | None,
    now: datetime,
    ip_hash: str | None = None,
    country: str | None = None,
) -> SignedIn:
    """Start a session for the account `uow` is scoped to, if the password matches.

    Unconfirmed accounts may sign in: confirmation gates what they can do, not who they are.
    """
    with tracer.start_as_current_span("identity.sign_in"):
        user = await repository.get_user(uow.session, uow.scope.user_id)
        if user is None or user.password_hash is None:
            # No password to check (an account made through a provider) looks like no account.
            await reject_sign_in(password)
        bind_user(user.id)
        if not await verify_password(user.password_hash, password):
            log.info("sign_in_failed")
            raise InvalidCredentialsError
        _refuse_deleting(user)
        token = await _open_session(
            uow, user_agent=user_agent, now=now, ip_hash=ip_hash, country=country
        )
        return SignedIn(token=token, account=_account(user))


async def record_sign_in_failure(
    database: Database, user_id: UUID | None, *, now: datetime, ip_hash: str | None
) -> None:
    """Audit a refused sign-in in a transaction of its own (the attempt's one has rolled back).

    `user_id` is the account that was tried, or None when none is known (anonymous).
    """
    with tracer.start_as_current_span("identity.record_sign_in_failure"):
        actor = Actor.anonymous() if user_id is None else Actor.user(user_id)
        async with database.user_tx(user_id or new_id()) as uow:
            await audit.record(uow, EventType.SIGN_IN, actor, Result.FAILURE, ip_hash, now=now)


async def oauth_sign_in(
    uow: UnitOfWork,
    *,
    provider: str,
    user_agent: str | None,
    now: datetime,
    ip_hash: str | None = None,
    country: str | None = None,
) -> SignedIn:
    """Start a session for the account `uow` is scoped to, which has linked this provider."""
    with tracer.start_as_current_span("identity.oauth_sign_in"):
        user = await repository.get_user(uow.session, uow.scope.user_id)
        if user is None:
            raise OAuthFailedError
        bind_user(user.id)
        _refuse_deleting(user)
        token = await _open_session(
            uow, user_agent=user_agent, now=now, ip_hash=ip_hash, country=country
        )
        log.info("oauth_signed_in", provider=provider)
        return SignedIn(token=token, account=_account(user))


async def oauth_sign_up(
    uow: UnitOfWork,
    *,
    provider: str,
    subject: str,
    email: str,
    email_verified: bool,
    user_agent: str | None,
    now: datetime,
    links: Links | None,
    ip_hash: str | None = None,
    country: str | None = None,
) -> tuple[SignedIn, EmailMessage | None]:
    """Create the account `uow` is scoped to from a provider profile, and sign it in.

    An address that already has an account is refused, whatever the provider says about it: it
    links only after the owner signs in with their existing method. A provider that does not
    vouch for the address leaves the account unconfirmed, as after a password sign-up (confirmed
    at once when the instance sends no email).
    """
    email = emails.normalize(email)
    if not emails.is_valid(email) or email == demo_rules.DEMO_EMAIL:
        log.info("oauth_failed", provider=provider)
        raise OAuthFailedError
    with tracer.start_as_current_span("identity.oauth_sign_up"):
        user_id = uow.scope.user_id
        created = await repository.insert_user(
            uow.session, user_id=user_id, email=email, password_hash=None, now=now
        )
        if not created:
            # No user_ref: the id chosen for this request belongs to no account.
            log.info("oauth_email_in_use", provider=provider)
            raise OAuthEmailInUseError
        bind_user(user_id)
        await _link(uow, provider=provider, subject=subject, now=now, ip_hash=ip_hash)
        confirmed = email_verified or links is None
        message = None
        if confirmed:
            await repository.confirm_email(uow.session, user_id, now)
        elif links is not None:
            token = await _issue_token(uow, "confirm_email", now)
            message = mail.confirmation(email, links.confirm(token))
        session_token = await _open_session(
            uow, user_agent=user_agent, now=now, ip_hash=ip_hash, country=country
        )
        log.info("oauth_signed_up", provider=provider)
        account = Account(id=user_id, email=email, email_confirmed=confirmed, created_at=now)
        return SignedIn(token=session_token, account=account), message


async def link_oauth(
    uow: UnitOfWork, *, provider: str, subject: str, now: datetime, ip_hash: str | None = None
) -> None:
    """Link a provider account to the signed-in user `uow` is scoped to.

    One linked to someone else, or a second account of the same provider, is
    `OAuthAccountInUseError`.
    """
    with tracer.start_as_current_span("identity.link_oauth"):
        await _link(uow, provider=provider, subject=subject, now=now, ip_hash=ip_hash)
        log.info("oauth_linked", provider=provider)


async def authenticate(uow: UnitOfWork, *, token: str, now: datetime) -> UUID | None:
    """The id of the working session this token belongs to, or None.

    An idle session is revoked here, so the caller must commit before it answers 401. A working
    session records its use, at most once per `TOUCH_INTERVAL`.
    """
    with tracer.start_as_current_span("identity.authenticate"):
        row = await repository.get_session(uow.session, hash_token(token))
        if row is None:
            return None
        bind_user(row.user_id)
        match session_rules.state(row.revoked_at, row.last_seen_at, now):
            case "revoked":
                return None
            case "idle":
                await repository.revoke_session(uow.session, row.id, now)
                log.info("session_revoked", reason="idle")
                await _audit(uow, EventType.SESSION_REVOKED, now, None)
                return None
            case "active":
                if session_rules.needs_touch(row.last_seen_at, now):
                    await repository.touch_session(uow.session, row.id, now)
                return row.id


async def session_working(uow: UnitOfWork, *, session_id: UUID, now: datetime) -> bool:
    """Whether a session the caller opened still works (not revoked, not idle). Read only: a
    stream asks this between reads and never records a use."""
    with tracer.start_as_current_span("identity.session_working"):
        return await repository.session_working(
            uow.session, session_id, idle_after=now - session_rules.IDLE_LIMIT
        )


async def sign_out(
    uow: UnitOfWork, *, session_id: UUID, now: datetime, ip_hash: str | None = None
) -> None:
    with tracer.start_as_current_span("identity.sign_out"):
        await repository.revoke_session(uow.session, session_id, now)
        log.info("session_revoked", reason="sign_out")
        await _audit(uow, EventType.SESSION_REVOKED, now, ip_hash)


@dataclass(frozen=True, slots=True)
class SessionInfo:
    """One session as its owner sees it."""

    id: UUID
    device: str
    country: str | None
    created_at: datetime
    last_seen_at: datetime
    current: bool


@dataclass(frozen=True, slots=True)
class SessionPage:
    items: list[SessionInfo]
    next_cursor: str | None


async def list_sessions(
    uow: UnitOfWork, *, current_id: UUID | None, cursor: str | None, limit: int, now: datetime
) -> SessionPage:
    """The caller's working sessions, newest first, one page after `cursor`.

    A cursor this service did not make raises `ValueError`.
    """
    with tracer.start_as_current_span("identity.list_sessions"):
        after = None
        if cursor is not None:
            decoded = devices.decode_cursor(cursor)
            if decoded is None:
                raise ValueError("not a cursor")
            after = (decoded.created_at, decoded.session_id)
        rows = await repository.list_sessions(
            uow.session, idle_after=now - session_rules.IDLE_LIMIT, after=after, limit=limit + 1
        )
        page = rows[:limit]
        items = [
            SessionInfo(
                id=row.id,
                device=devices.device_label(row.user_agent),
                country=row.country,
                created_at=row.created_at,
                last_seen_at=row.last_seen_at,
                current=row.id == current_id,
            )
            for row in page
        ]
        more = len(rows) > limit
        next_cursor = None
        if more:
            last = page[-1]
            next_cursor = devices.encode_cursor(devices.Cursor(last.created_at, last.id))
        return SessionPage(items=items, next_cursor=next_cursor)


async def revoke_session(
    uow: UnitOfWork,
    *,
    session_id: UUID,
    current_id: UUID | None,
    now: datetime,
    ip_hash: str | None = None,
) -> None:
    """Revoke another working session of the caller.

    `NotFoundError` for an id that is not one of the caller's working sessions (another user's
    included); `SessionIsCurrentError` for the session making the request.
    """
    with tracer.start_as_current_span("identity.revoke_session"):
        if session_id == current_id:
            raise SessionIsCurrentError
        revoked = await repository.revoke_working_session(
            uow.session, session_id, now=now, idle_after=now - session_rules.IDLE_LIMIT
        )
        if not revoked:
            raise NotFoundError
        log.info("session_revoked", reason="revoked_by_user", session_id=str(session_id))
        await _audit(uow, EventType.SESSION_REVOKED, now, ip_hash)


def _refuse_deleting(user: UserRow) -> None:
    """A deleting account signs in nowhere: no session, no row, the same message every time."""
    if user.status == "deleting":
        log.info("sign_in_refused_deleting")
        raise AccountDeletingError


async def begin_deletion(uow: UnitOfWork, *, now: datetime, ip_hash: str | None = None) -> None:
    """Mark the caller's account `deleting` and revoke all its sessions (the row is the job).

    `NotFoundError` when the account is not active (a second request, or an account that is
    gone). The audit row is anonymised when the deletion job runs.
    """
    with tracer.start_as_current_span("identity.begin_deletion"):
        if not await repository.mark_deleting(uow.session, uow.scope.user_id, now):
            raise NotFoundError
        revoked = await repository.revoke_user_sessions(uow.session, uow.scope.user_id, now)
        log.info("session_revoked", reason="account_deletion", count=revoked)
        await _audit(uow, EventType.ACCOUNT_DELETION_REQUESTED, now, ip_hash)


async def require_active(uow: UnitOfWork) -> None:
    """Refuse new work for an account that is being deleted (`AccountDeletingError`).

    Call it at the start of every write a learner starts: a topic, an answer, a tutor message.
    It holds a share lock on the account row until the transaction ends, so a deletion request
    cannot commit between this check and the writes that follow. A read-only transaction (a demo
    visitor's) writes nothing and has nothing for that lock to protect, so it is not checked.
    """
    if uow.read_only:
        return
    if await repository.status_for_share(uow.session, uow.scope.user_id) == "deleting":
        raise AccountDeletingError


async def is_demo(uow: UnitOfWork) -> bool:
    """Whether the caller is the shared demo account."""
    return await repository.is_demo(uow.session, uow.scope.user_id)


async def demo_user_id(database: Database) -> UUID | None:
    """The demo account's id, for a visitor starting the demo (no user is known yet)."""
    return await repository.demo_user_id(database)


async def seed_demo_account(session: AsyncSession, *, now: datetime) -> UUID | None:
    """Make the demo account if it is missing, with a password nobody knows, and return its id.
    Run by the operator command under the migrate role. None: the demo address is taken."""
    password_hash = await hash_password(new_token())
    return await repository.seed_demo_user(
        session,
        user_id=new_id(),
        email=demo_rules.DEMO_EMAIL,
        password_hash=password_hash,
        now=now,
    )


@dataclass(frozen=True, slots=True)
class SeededSession:
    """A sessions-page row for the demo account: a fixture row with a digest no cookie matches,
    and the sign-in it stands for in the access log."""

    digest: bytes
    user_agent: str
    country: str
    at: datetime


async def seed_sessions(uow: UnitOfWork, rows: Sequence[SeededSession]) -> None:
    """Write the demo account's fixture sessions and their sign-in entries, in the seed's
    transaction. No cookie is issued; the rows are the only ones a visitor sees in those lists."""
    for row in rows:
        await repository.insert_session(
            uow.session,
            session_id=new_id(),
            user_id=uow.scope.user_id,
            digest=row.digest,
            user_agent=row.user_agent[:USER_AGENT_MAX_LENGTH],
            country=devices.country_code(row.country),
            now=row.at,
        )
        await _audit(uow, EventType.SIGN_IN, row.at, None)
        await _audit(uow, EventType.SESSION_CREATED, row.at, None)


async def me(uow: UnitOfWork) -> Account:
    with tracer.start_as_current_span("identity.me"):
        user = await repository.get_user(uow.session, uow.scope.user_id)
        if user is None:
            raise NotFoundError
        return _account(user)


async def _open_session(
    uow: UnitOfWork,
    *,
    user_agent: str | None,
    now: datetime,
    ip_hash: str | None,
    country: str | None,
) -> str:
    """Insert a session for the account `uow` is scoped to; the token for its cookie.

    Every way of signing in opens its session here, so each leaves the same two audit rows.
    """
    token = new_token()
    await repository.insert_session(
        uow.session,
        session_id=new_id(),
        user_id=uow.scope.user_id,
        digest=hash_token(token),
        user_agent=None if user_agent is None else user_agent[:USER_AGENT_MAX_LENGTH],
        country=devices.country_code(country),
        now=now,
    )
    log.info("session_created")
    await _audit(uow, EventType.SIGN_IN, now, ip_hash)
    await _audit(uow, EventType.SESSION_CREATED, now, ip_hash)
    return token


async def _audit(
    uow: UnitOfWork, event_type: EventType, now: datetime, ip_hash: str | None
) -> None:
    """A success row for the account `uow` is scoped to."""
    actor = Actor.user(uow.scope.user_id)
    await audit.record(uow, event_type, actor, Result.SUCCESS, ip_hash, now=now)


async def _link(
    uow: UnitOfWork, *, provider: str, subject: str, now: datetime, ip_hash: str | None
) -> None:
    linked = await repository.insert_oauth_account(
        uow.session,
        account_id=new_id(),
        user_id=uow.scope.user_id,
        provider=provider,
        subject=subject,
        now=now,
    )
    if not linked:  # taken by another account, or this user already has one for the provider
        raise OAuthAccountInUseError
    await _audit(uow, EventType.OAUTH_LINKED, now, ip_hash)


def _account(user: UserRow) -> Account:
    return Account(
        id=user.id,
        email=user.email,
        email_confirmed=user.email_confirmed_at is not None,
        created_at=user.created_at,
    )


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
