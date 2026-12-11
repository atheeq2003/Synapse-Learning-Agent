"""The review reminder email: a fixed template. The only user-specific text is the count and the
signed unsubscribe link, which is built from `WEB_BASE_URL` and the secret."""

from dataclasses import dataclass
from urllib.parse import quote

from synapse.learning.core.reminders import subject
from synapse.platform.email import EmailMessage


@dataclass(frozen=True, slots=True)
class Links:
    web_base_url: str  # no trailing slash
    unsubscribe_token: str

    def review(self) -> str:
        return f"{self.web_base_url}/review"

    def unsubscribe(self) -> str:
        return f"{self.web_base_url}/unsubscribe?token={quote(self.unsubscribe_token)}"


def reminder(to: str, due: int, links: Links) -> EmailMessage:
    return EmailMessage(
        to=to,
        subject=subject(due),
        text=(
            f"{subject(due)}\n\n"
            f"Open your reviews: {links.review()}\n\n"
            "Reminders are sent at most once a day, and only when reviews are due.\n"
            f"To stop these reminders, open this link (no sign-in needed): {links.unsubscribe()}\n"
        ),
    )
