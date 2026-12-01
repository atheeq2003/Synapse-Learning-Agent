"""The identity emails: fixed templates. The only user text in them is the address."""

from dataclasses import dataclass
from datetime import timedelta
from urllib.parse import quote

from synapse.identity.core.tokens import LIFETIMES, TokenPurpose
from synapse.platform.email import EmailMessage


@dataclass(frozen=True, slots=True)
class Links:
    """Links into the web app, built from `WEB_BASE_URL` (no trailing slash)."""

    web_base_url: str

    def confirm(self, token: str) -> str:
        return f"{self.web_base_url}/confirm?token={quote(token)}"

    def reset_password(self, token: str) -> str:
        return f"{self.web_base_url}/reset-password?token={quote(token)}"

    def sign_in(self) -> str:
        return f"{self.web_base_url}/sign-in"

    def forgot_password(self) -> str:
        return f"{self.web_base_url}/reset-password"


def duration(delta: timedelta) -> str:
    """`1 hour`, `24 hours`, `30 minutes`: whole hours when it divides evenly, else minutes."""
    minutes = int(delta.total_seconds() // 60)
    count, unit = (minutes // 60, "hour") if minutes % 60 == 0 else (minutes, "minute")
    return f"{count} {unit}" if count == 1 else f"{count} {unit}s"


def _lifetime(purpose: TokenPurpose) -> str:
    return duration(LIFETIMES[purpose])


def confirmation(to: str, link: str) -> EmailMessage:
    return EmailMessage(
        to=to,
        subject="Confirm your email for Synapse",
        text=(
            "Confirm your email address to start learning with Synapse:\n\n"
            f"{link}\n\n"
            f"The link works once and expires in {_lifetime('confirm_email')}. "
            "If you did not sign up, ignore this email.\n"
        ),
    )


def password_reset(to: str, link: str) -> EmailMessage:
    return EmailMessage(
        to=to,
        subject="Reset your Synapse password",
        text=(
            "Set a new password for your Synapse account:\n\n"
            f"{link}\n\n"
            f"The link works once and expires in {_lifetime('reset_password')}. "
            "If you did not ask for this, ignore this email; your password stays the same.\n"
        ),
    )


def already_registered(to: str, links: Links) -> EmailMessage:
    return EmailMessage(
        to=to,
        subject="You already have a Synapse account",
        text=(
            "Someone tried to sign up to Synapse with this email address.\n\n"
            "You already have an account. Sign in or reset your password.\n\n"
            f"Sign in: {links.sign_in()}\n"
            f"Reset your password: {links.forgot_password()}\n\n"
            "If this was not you, ignore this email.\n"
        ),
    )
