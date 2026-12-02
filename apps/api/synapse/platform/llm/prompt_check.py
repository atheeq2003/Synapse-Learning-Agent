"""CI check for prompt files: they parse, their schemas are content-only, and none was edited.

A prompt version is immutable: a change is a new `v<N+1>.md`. Edited, renamed or deleted
`prompts/<name>/v<N>.md` files since the base commit are reported; added files are fine.
"""

import re
import shutil
import subprocess
from pathlib import Path
from typing import Final

from synapse.platform.llm.errors import LlmError
from synapse.platform.llm.prompts import DEFAULT_ROOT, PromptStore

VERSION_FILE: Final = re.compile(r"[^/]+/v[1-9][0-9]*\.md")
DEFAULT_BASE: Final = "origin/main"


class PromptCheckError(Exception):
    """The check could not run (no git, unknown base). Not a finding about a prompt."""


def changed_prompt_files(root: Path, base: str) -> list[str]:
    """Prompt files under `root` that differ from `base` by anything other than being added."""
    git = shutil.which("git")
    if git is None:
        raise PromptCheckError("git is not installed")
    if base.startswith("-"):
        raise PromptCheckError("base must be a branch, tag or commit")
    result = subprocess.run(  # noqa: S603 - fixed arguments; `base` cannot look like an option
        [
            git,
            "diff",
            "--name-status",
            "--relative",
            "--find-renames",
            "--no-ext-diff",
            f"{base}...HEAD",
            "--",
            ".",
        ],
        cwd=root,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    if result.returncode != 0:
        raise PromptCheckError(f"cannot compare with {base}: is it fetched?")
    changed: list[str] = []
    for line in result.stdout.splitlines():
        status, *paths = line.split("\t")
        if status.startswith("A"):
            continue
        changed.extend(path for path in paths if VERSION_FILE.fullmatch(path))
    return sorted(set(changed))


def check_prompts(root: Path = DEFAULT_ROOT, base: str | None = DEFAULT_BASE) -> list[str]:
    """Problems found, one line each. Empty means every prompt is fine."""
    problems: list[str] = []
    try:
        for prompt in PromptStore(root).all():
            if prompt.meta.output_schema is not None:
                prompt.output_model()
    except LlmError as error:
        problems.append(str(error))
    if base is not None:
        problems.extend(
            f"{path}: an existing prompt version was changed; add a new version instead"
            for path in changed_prompt_files(root, base)
        )
    return problems
