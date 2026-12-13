"""`/v1/auth`: sign up, confirm the email address, reset a forgotten password, sign in and out.

Only sign-out needs a session (and the CSRF header); the rest come before one exists. Answers
never say whether an address has an account: sign-up, resend and reset requests all answer 202,
and sign-in answers the same 401 for an unknown address and a wrong password. Mail goes out
after the transaction commits, as a background task, so a slow or failing provider changes
neither the answer nor its timing.
"""

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, BackgroundTasks, Depends, Request, Response
from pydantic import AfterValidator, BaseModel, Field, SecretStr

from synapse.http.client import ClientIpHash, Limit, client_country, rate_limited
from synapse.http.effects import effects
from synapse.http.session import (
    CurrentSession,
    clear_session_cookies,
    csrf_header,
    set_session_cookies,
)
from synapse.http.v1.me import Me
from synapse.identity import service
from synapse.identity.core import emails, passwords_policy
from synapse.identity.errors import InvalidCredentialsError
from synapse.identity.mail import Links
from synapse.platform.db import Database
from synapse.platform.email import EmailMessage, Mailer, send_quietly
from synapse.platform.ids import new_id
from synapse.platform.settings import Settings

router = APIRouter(prefix="/auth")


def _email(value: str) -> str:
    normalized = emails.normalize(value)
    if not emails.is_valid(normalized):
        raise ValueError("not an email address")
    return normalized


# Trimmed and lower-cased here, so every route and the service see one form.
Email = Annotated[
    str,
    Field(max_length=emails.MAX_LENGTH, json_schema_extra={"format": "email"}),
    AfterValidator(_email),
]
Password = Annotated[
    SecretStr,
    Field(min_length=passwords_policy.MIN_LENGTH, max_length=passwords_policy.MAX_LENGTH),
]
Token = Annotated[str, Field(min_length=1, max_length=256)]


class SignUp(BaseModel):
    email: Email
    password: Password


class SignIn(BaseModel):
    email: Email
    # No length rule beyond the policy's maximum: a wrong password is a 401 like any other.
    password: Annotated[SecretStr, Field(min_length=1, max_length=passwords_policy.MAX_LENGTH)]


class ConfirmEmail(BaseModel):
    token: Token


class EmailAddress(BaseModel):
    email: Email


class PasswordResetConfirm(BaseModel):
    token: Token
    new_password: Password


@dataclass(frozen=True, slots=True)
class _Context:
    database: Database
    mailer: Mailer | None
    links: Links | None


def links_for(settings: Settings) -> Links | None:
    """Where emailed links point; None when the instance sends no email."""
    # Settings refuse to start with email on and no WEB_BASE_URL; the second check is for mypy.
    sends_email = settings.flags().email and settings.web_base_url is not None
    return Links(settings.web_base_url) if sends_email and settings.web_base_url else None


def _context(request: Request) -> _Context:
    return _Context(
        database=request.app.state.database,
        mailer=request.app.state.mailer,
        links=links_for(request.app.state.settings),
    )


def _now() -> datetime:
    return datetime.now(UTC)


def _accepted(
    background: BackgroundTasks, mailer: Mailer | None, message: EmailMessage | None
) -> Response:
    background.add_task(send_quietly, mailer, message)
    return Response(status_code=202)


@router.post("/sign-up", status_code=202, response_class=Response, openapi_extra=effects("write"))
async def sign_up(
    body: SignUp,
    request: Request,
    background: BackgroundTasks,
    _limit: Annotated[Limit, Depends(rate_limited("sign_up"))],
) -> Response:
    """Create an account. A confirmation link is emailed when the instance sends email.

    429 `rate_limited` above the per-IP limit.
    """
    context = _context(request)
    async with context.database.user_tx(new_id()) as uow:
        message = await service.sign_up(
            uow,
            email=body.email,
            password=body.password.get_secret_value(),
            now=_now(),
            links=context.links,
        )
    return _accepted(background, context.mailer, message)


@router.post(
    "/confirm-email", status_code=204, response_class=Response, openapi_extra=effects("write")
)
async def confirm_email(
    body: ConfirmEmail,
    request: Request,
    _limit: Annotated[Limit, Depends(rate_limited("confirm_email"))],
) -> Response:
    """Confirm the address with the token from the emailed link.

    429 `rate_limited` above the per-IP limit.
    """
    context = _context(request)
    user_id = await service.user_for_token(context.database, body.token)
    async with context.database.user_tx(user_id) as uow:
        await service.confirm_email(uow, token=body.token, now=_now())
    return Response(status_code=204)


@router.post(
    "/confirm-email/resend",
    status_code=202,
    response_class=Response,
    openapi_extra=effects("write"),
)
async def resend_confirmation(
    body: EmailAddress,
    request: Request,
    background: BackgroundTasks,
    limit: Annotated[Limit, Depends(rate_limited("confirm_resend"))],
) -> Response:
    """Email a new confirmation link, if the address has an unconfirmed account.

    429 `rate_limited` above the per-IP or per-address limit.
    """
    await limit.for_account(body.email)
    context = _context(request)
    message = None
    user_id = await service.find_user_by_email(context.database, body.email)
    if user_id is not None:
        async with context.database.user_tx(user_id) as uow:
            message = await service.resend_confirmation(uow, now=_now(), links=context.links)
    return _accepted(background, context.mailer, message)


@router.post(
    "/password-reset", status_code=202, response_class=Response, openapi_extra=effects("write")
)
async def request_password_reset(
    body: EmailAddress,
    request: Request,
    background: BackgroundTasks,
    limit: Annotated[Limit, Depends(rate_limited("password_reset"))],
) -> Response:
    """Email a password reset link, if the address has an account.

    429 `rate_limited` above the per-IP or per-address limit.
    """
    await limit.for_account(body.email)
    context = _context(request)
    message = None
    user_id = await service.find_user_by_email(context.database, body.email)
    if user_id is not None:
        async with context.database.user_tx(user_id) as uow:
            message = await service.request_password_reset(uow, now=_now(), links=context.links)
    return _accepted(background, context.mailer, message)


@router.post(
    "/password-reset/confirm",
    status_code=204,
    response_class=Response,
    openapi_extra=effects("write"),
)
async def reset_password(
    body: PasswordResetConfirm,
    request: Request,
    ip: ClientIpHash,
    _limit: Annotated[Limit, Depends(rate_limited("password_reset_confirm"))],
) -> Response:
    """Set a new password with the token from the emailed link.

    429 `rate_limited` above the per-IP limit.
    """
    context = _context(request)
    user_id = await service.user_for_token(context.database, body.token)
    async with context.database.user_tx(user_id) as uow:
        await service.reset_password(
            uow,
            token=body.token,
            new_password=body.new_password.get_secret_value(),
            now=_now(),
            ip_hash=ip,
        )
    return Response(status_code=204)


@router.post("/sign-in", openapi_extra=effects("write"))
async def sign_in(
    body: SignIn,
    request: Request,
    response: Response,
    ip: ClientIpHash,
    limit: Annotated[Limit, Depends(rate_limited("sign_in"))],
) -> Me:
    """Start a session: sets the `synapse_session` and `synapse_csrf` cookies.

    401 `invalid_credentials` for an unknown address or a wrong password alike; 429
    `rate_limited` above the per-IP or per-address limit. A wrong password or unknown address is
    audited as a failed sign-in; a 429 writes no row.
    """
    await limit.for_account(body.email)
    context = _context(request)
    password = body.password.get_secret_value()
    user_id = await service.find_user_by_email(context.database, body.email)
    try:
        if user_id is None:
            await service.reject_sign_in(password)
        async with context.database.user_tx(user_id) as uow:
            signed_in = await service.sign_in(
                uow,
                password=password,
                user_agent=request.headers.get("user-agent"),
                country=client_country(request),
                now=_now(),
                ip_hash=ip,
            )
    except InvalidCredentialsError:
        await service.record_sign_in_failure(context.database, user_id, now=_now(), ip_hash=ip)
        raise
    set_session_cookies(response, request.app.state.settings, signed_in.token)
    return Me.of(signed_in.account)


@router.post(
    "/sign-out",
    status_code=204,
    response_class=Response,
    openapi_extra={**effects("write"), **csrf_header()},
)
async def sign_out(
    _limit: Annotated[Limit, Depends(rate_limited("write", per_user=True))],
    principal: CurrentSession,
    request: Request,
    ip: ClientIpHash,
) -> Response:
    """End this session and clear its cookies. Needs the `X-Synapse-CSRF` header."""
    await service.sign_out(principal.uow, session_id=principal.session_id, now=_now(), ip_hash=ip)
    response = Response(status_code=204)
    clear_session_cookies(response, request.app.state.settings)
    return response
