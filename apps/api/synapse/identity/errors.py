"""Identity errors. Mapped to HTTP statuses in `synapse.http.problems`."""

from synapse.errors import DomainError


class TokenInvalidError(DomainError):
    """Unknown token, or one made for another purpose."""

    code = "token_invalid"
    detail = "This link is not valid. Ask for a new one."


class TokenExpiredError(DomainError):
    code = "token_expired"
    detail = "This link has expired. Ask for a new one."


class TokenUsedError(DomainError):
    code = "token_used"
    detail = "This link has already been used."


class EmailNotConfirmedError(DomainError):
    code = "email_not_confirmed"
    detail = "Confirm your email address first. Check your inbox for the link."


class InvalidCredentialsError(DomainError):
    """Wrong password or unknown email: the two look the same."""

    code = "invalid_credentials"
    detail = "The email address or password is not right."


class NotAuthenticatedError(DomainError):
    """No session cookie, or one that is unknown, revoked or idle: the four look the same."""

    code = "not_authenticated"
    detail = "Sign in to continue."


class CsrfFailedError(DomainError):
    code = "csrf_failed"
    detail = "The request is missing its CSRF header, or it does not match. Reload and try again."


class OAuthEmailInUseError(DomainError):
    """The provider's email belongs to an account that has not linked this provider."""

    code = "oauth_email_in_use"
    detail = (
        "An account with this email exists. Sign in with your existing method to link "
        "this provider."
    )


class OAuthAccountInUseError(DomainError):
    """The provider account, or this provider for this user, is already linked."""

    code = "oauth_account_in_use"
    detail = "That account is already linked to a sign-in."


class OAuthFailedError(DomainError):
    """The OAuth flow did not finish; the reason is never shown (it may quote the provider)."""

    code = "oauth_failed"
    detail = "Signing in with that provider did not work. Try again."


class SessionIsCurrentError(DomainError):
    """The session to revoke is the one making the request: signing out is the way."""

    code = "session_is_current"
    detail = "This is the session you are using. Sign out instead."


class AccountDeletingError(DomainError):
    """The account is being deleted: nothing can sign in to it."""

    code = "account_deleting"
    detail = "Your account is being deleted. This finishes within 24 hours."


class DemoReadOnlyError(DomainError):
    """A visitor to the demo account asked for a write, or for an LLM call: nothing is changed."""

    code = "demo_read_only"
    detail = "Read-only demo. Sign up to learn your own topics."


class DemoUnavailableError(DomainError):
    """The instance offers the demo, but its demo account has not been seeded yet."""

    code = "demo_unavailable"
    detail = "The demo is not available right now. Try again later."
