"""The public pages name spans, log events and metrics. Each name must exist in the code, so a
renamed span cannot leave the docs describing one that is gone. Run with the other docs tests:
`uv run --no-project --with pytest pytest tools/docs`."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from check_links import REPO

CODE: Path = REPO / "apps" / "api" / "synapse"
PAGES: tuple[Path, ...] = (REPO / "docs" / "trace-example.md",)

NAME = re.compile(r"`((?:agents|synapse\.agent|agent_)[a-z0-9_.]*[a-z0-9_])`")


def code_text() -> str:
    return "\n".join(p.read_text(encoding="utf-8") for p in CODE.rglob("*.py"))


def names_in(page: Path) -> set[str]:
    return set(NAME.findall(page.read_text(encoding="utf-8")))


@pytest.mark.parametrize("page", PAGES, ids=lambda p: p.name)
def test_every_named_span_event_and_metric_exists_in_code(page: Path) -> None:
    source = code_text()
    names = names_in(page)
    assert names, f"{page.name} names no spans, events or metrics: the check would pass for nothing"
    missing = sorted(name for name in names if name not in source)
    assert missing == [], f"{page.name} names things the code does not have: {missing}"
