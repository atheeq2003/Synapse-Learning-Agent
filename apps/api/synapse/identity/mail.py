"""The identity emails: fixed templates. The only user text in them is the address."""

from dataclasses import dataclass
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


def _hours(purpose: TokenPurpose) -> int:
    return int(LIFETIMES[purpose].total_seconds() // 3600)


def confirmation(to: str, link: str) -> EmailMessage:
    return EmailMessage(
        to=to,
        subject="Confirm your email for Synapse",
        text=(
            "Confirm your email address to start learning with Synapse:\n\n"
            f"{link}\n\n"
            f"The link works once and expires in {_hours('confirm_email')} hours. "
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
            f"The link works once and expires in {_hours('reset_password')} hour. "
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
