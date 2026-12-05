"""Analogy blocks in a tutor message. Pure text work; no I/O.

The tutor puts each analogy in a fenced block whose info string is `analogy:<id>`:

    ```analogy:a1
    Think of a loop as a record player: the same groove, again and again.
    ```

The id is a short stable name (lower-case letters, digits and `-`, up to 24 characters). The text
is model output and the learner may have steered it, so nothing here may fail on it: a fence that
is never closed, a body that is too long, an id that is not well formed or a block that sits
inside another code block is plain text, not an analogy. Only the first `MAX_BLOCKS` blocks count.
"""

import re
from collections.abc import Collection
from dataclasses import dataclass
from typing import Final

MAX_BLOCKS: Final = 12
MAX_BODY_CHARS: Final = 3000
ID_PATTERN: Final = r"[a-z0-9][a-z0-9-]{0,23}"

_FENCE: Final = re.compile(r"^(?P<fence>`{3,}|~{3,})(?P<info>[^\n]*)$")
_ANALOGY_INFO: Final = re.compile(rf"^analogy:(?P<id>{ID_PATTERN})[ \t]*$")
_EXTRA_BLANKS: Final = re.compile(r"\n{3,}")


@dataclass(frozen=True, slots=True)
class Block:
    id: str
    first_line: int  # the opening fence, a 0-based index into the message's lines
    last_line: int  # the closing fence (inclusive)
    body: str


def _closes(line: str, opener: str) -> bool:
    stripped = line.rstrip()
    return (
        len(stripped) >= len(opener)
        and stripped == stripped[0] * len(stripped)
        and stripped[0] == opener[0]
    )


def find_blocks(text: str) -> tuple[Block, ...]:
    """The well-formed analogy blocks of `text`, in order. A repeated id is returned each time."""
    lines = text.split("\n")
    blocks: list[Block] = []
    index = 0
    while index < len(lines) and len(blocks) < MAX_BLOCKS:
        opening = _FENCE.match(lines[index])
        if opening is None:
            index += 1
            continue
        fence = opening["fence"]
        closing = next((n for n in range(index + 1, len(lines)) if _closes(lines[n], fence)), None)
        if closing is None:  # never closed: the rest is not a fence at all
            index += 1
            continue
        found = _ANALOGY_INFO.match(opening["info"].strip())
        body = "\n".join(lines[index + 1 : closing])
        if found is not None and len(body) <= MAX_BODY_CHARS:
            blocks.append(Block(found["id"], index, closing, body))
        # A fence that is not an analogy (code, say) is skipped whole, so an analogy marker
        # inside it stays text.
        index = closing + 1
    return tuple(blocks)


def remove_blocks(text: str, ids: Collection[str]) -> str:
    """`text` without every analogy block whose id is in `ids`; the rest is kept as it is."""
    wanted = set(ids)
    if not wanted:
        return text
    dropped = {
        n
        for block in find_blocks(text)
        if block.id in wanted
        for n in range(block.first_line, block.last_line + 1)
    }
    if not dropped:
        return text
    kept = [line for n, line in enumerate(text.split("\n")) if n not in dropped]
    return _EXTRA_BLANKS.sub("\n\n", "\n".join(kept)).strip()
