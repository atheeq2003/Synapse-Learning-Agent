"""One error shape for every response: RFC 9457 `application/problem+json`.

Each problem carries a stable snake_case `code` (the contract clients rely on), a URN `type`
built from it, and the request id that the `X-Request-ID` header also carries. Bodies never hold
exception text, user input or anything else the client did not already know.
"""

import re
from collections.abc import Mapping
from http import HTTPStatus
from typing import Final

import structlog
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from pydantic.json_schema import SkipJsonSchema
from starlette.exceptions import HTTPException as StarletteHTTPException

from synapse.errors import DomainError, RateLimitedError
from synapse.platform.llm.errors import LlmKeyError
from synapse.platform.telemetry import report_exception

PROBLEM_MEDIA_TYPE: Final = "application/problem+json"
TYPE_PREFIX: Final = "urn:synapse:problem:"

INTERNAL_ERROR: Final = "internal_error"
VALIDATION_FAILED: Final = "validation_failed"

# The one place an error code gets its HTTP status. Every `DomainError` subclass's code must be
# here (a unit test checks); HTTP-level codes are here so their status never drifts either.
STATUS_BY_CODE: Final[Mapping[str, int]] = {
    "oauth_failed": 400,
    "token_invalid": 400,
    "token_expired": 400,
    "token_used": 400,
    "invalid_credentials": 401,
    "not_authenticated": 401,
    "email_not_confirmed": 403,
    "budget_exceeded": 402,
    "demo_refused": 403,
    "demo_read_only": 403,
    "demo_unavailable": 503,
    "plan_deadline_passed": 422,
    "agent_daily_limit": 429,
    "map_allowance_exceeded": 429,
    "breaker_open": 503,
    "csrf_failed": 403,
    "topic_refused": 422,
    "invalid_sense": 422,
    "invalid_calibration": 422,
    "topic_already_resolved": 409,
    "topic_not_resolved": 409,
    "topic_unavailable": 503,
    "invalid_answer": 422,
    "probe_not_ready": 409,
    "quick_check_closed": 409,
    "explain_back_unavailable": 409,
    "review_not_due": 409,
    "reminder_settings_invalid": 422,
    "reminder_link_invalid": 400,
    "grader_unavailable": 503,
    "stream_in_progress": 409,
    "retry_not_possible": 409,
    "message_not_finished": 409,
    "idempotency_key_in_use": 409,
    "request_key_reused": 409,
    "export_not_ready": 409,
    "export_expired": 410,
    "unknown_block": 422,
    "question_not_checked": 422,
    "map_build_busy": 503,
    "map_not_ready": 409,
    "invalid_extension_depth": 422,
    "not_found": 404,
    "byo_key_format": 422,
    "byo_keys_unavailable": 503,
    "byo_key_invalid": 422,
    "byo_key_out_of_credit": 402,
    "byo_key_unreadable": 503,
    "method_not_allowed": 405,
    "session_is_current": 409,
    "oauth_email_in_use": 409,
    "oauth_account_in_use": 409,
    "account_deleting": 409,
    "deletion_not_confirmed": 422,
    "invalid_cursor": 422,
    "rate_limited": 429,
    VALIDATION_FAILED: 422,
    INTERNAL_ERROR: 500,
}

# Fixed details for problems that do not come from a `DomainError`.
_DETAILS: Final[Mapping[str, str]] = {
    "not_found": "The resource was not found.",
    "method_not_allowed": "This path does not accept that method.",
    VALIDATION_FAILED: "The request has invalid or missing values. See errors.",
    INTERNAL_ERROR: "Something went wrong on our side. Quote the request_id if you report it.",
}

log = structlog.get_logger("synapse.http")


class ValidationIssue(BaseModel):
    """Where a value was wrong and what kind of wrong; never the value or a message."""

    loc: list[str | int]
    type: str


class Problem(BaseModel):
    """An RFC 9457 problem. `code` is the stable contract; `errors` only on validation_failed."""

    type: str
    title: str
    status: int
    detail: str
    request_id: str
    code: str
    errors: list[ValidationIssue] | SkipJsonSchema[None] = None


def problem_response(
    *,
    code: str,
    status: int,
    request_id: str,
    detail: str | None = None,
    errors: list[ValidationIssue] | None = None,
    headers: Mapping[str, str] | None = None,
) -> JSONResponse:
    problem = Problem(
        type=TYPE_PREFIX + code,
        title=HTTPStatus(status).phrase,
        status=status,
        detail=detail if detail is not None else _DETAILS.get(code, HTTPStatus(status).phrase),
        request_id=request_id,
        code=code,
        errors=errors,
    )
    return JSONResponse(
        problem.model_dump(mode="json", exclude_none=True),
        status_code=status,
        headers=dict(headers) if headers else None,
        media_type=PROBLEM_MEDIA_TYPE,
    )


def internal_error(request_id: str) -> JSONResponse:
    return problem_response(code=INTERNAL_ERROR, status=500, request_id=request_id)


def _request_id(request: Request) -> str:
    # Set by `RequestContextMiddleware`; an app built without it (OpenAPI export) never serves.
    request_id = request.scope.get("state", {}).get("request_id")
    return request_id if isinstance(request_id, str) else ""


def _code_for_status(status: int) -> str:
    for code, mapped in STATUS_BY_CODE.items():
        if mapped == status:
            return code
    return re.sub(r"[^a-z0-9]+", "_", HTTPStatus(status).phrase.lower()).strip("_")


async def problem_handler(request: Request, exc: Exception) -> JSONResponse:
    """The handler for `DomainError`, `HTTPException` and request validation errors."""
    request_id = _request_id(request)
    if isinstance(exc, RequestValidationError):
        errors = [
            ValidationIssue(loc=list(error.get("loc", ())), type=str(error.get("type", "")))
            for error in exc.errors()
        ]
        return problem_response(
            code=VALIDATION_FAILED, status=422, request_id=request_id, errors=errors
        )
    if isinstance(exc, StarletteHTTPException):
        # Framework detail text is replaced by fixed words; headers (such as `Allow`) are kept.
        return problem_response(
            code=_code_for_status(exc.status_code),
            status=exc.status_code,
            request_id=request_id,
            headers=exc.headers,
        )
    if isinstance(exc, DomainError) and (status := STATUS_BY_CODE.get(exc.code)) is not None:
        headers = (
            {"Retry-After": str(exc.retry_after)} if isinstance(exc, RateLimitedError) else None
        )
        return problem_response(
            code=exc.code,
            status=status,
            detail=exc.detail,
            request_id=request_id,
            headers=headers,
        )
    # A domain code without a status is a bug here, not the client's fault.
    log.error("problem_code_unmapped", code=getattr(exc, "code", None))
    report_exception(exc)
    return internal_error(request_id)


# A learner's own key failed: the status and words name the key, never its value.
_KEY_STATUS: Final[Mapping[str, int]] = {
    "invalid": 422,
    "out_of_credit": 402,
    "unreadable": 503,
    "unavailable": 503,
}
_KEY_WORDS: Final[Mapping[str, str]] = {
    "invalid": "was rejected by the provider",
    "out_of_credit": "has no credit left",
    "unreadable": "could not be read; save it again",
    "unavailable": "cannot be used on this instance right now",
}
_PROVIDER_NAMES: Final[Mapping[str, str]] = {"anthropic": "Anthropic"}


async def llm_key_problem_handler(request: Request, exc: Exception) -> JSONResponse:
    """A learner's key that cannot be used: a clear problem naming the key. There is no fallback
    to the instance key, so the learner sees this and decides what to do."""
    assert isinstance(exc, LlmKeyError)  # noqa: S101 - registered for this class only
    provider = _PROVIDER_NAMES.get(exc.provider, "Provider")
    return problem_response(
        code=f"byo_key_{exc.reason}",
        status=_KEY_STATUS.get(exc.reason, 503),
        detail=f"Your {provider} key {_KEY_WORDS.get(exc.reason, 'could not be used')}."
        " Check it in Settings, LLM key.",
        request_id=_request_id(request),
    )


def install_problem_handlers(app: FastAPI) -> None:
    """Every error becomes problem+json. Unhandled exceptions get theirs from the middleware."""
    for error_class in (DomainError, StarletteHTTPException, RequestValidationError):
        app.add_exception_handler(error_class, problem_handler)
    app.add_exception_handler(LlmKeyError, llm_key_problem_handler)
