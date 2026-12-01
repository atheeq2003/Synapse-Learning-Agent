"""Email addresses as accounts store and look them up."""

import re
from typing import Final

MAX_LENGTH: Final = 254
# Never in either part: whitespace, control characters (Postgres text cannot hold NUL), and the
# characters that separate or quote addresses in mail headers.
_EXCLUDED: Final = r"@\s\x00-\x1f\x7f,;<>\"()\[\]\\"
_LOCAL: Final = rf"[^{_EXCLUDED}]+"
_LABEL: Final = rf"[^{_EXCLUDED}.]+"
# One `@`, something before it, and a dotted domain after it. Deliverability is proven by the
# confirmation link, not by this pattern.
_SHAPE: Final = re.compile(rf"{_LOCAL}@{_LABEL}(\.{_LABEL})+")


def normalize(raw: str) -> str:
    """Trimmed and lower-cased: the one form stored in `users.email` and used for lookups."""
    return raw.strip().lower()


def is_valid(email: str) -> bool:
    """For a normalized address."""
    return len(email) <= MAX_LENGTH and _SHAPE.fullmatch(email) is not None
