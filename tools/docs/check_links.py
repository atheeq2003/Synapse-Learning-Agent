"""Check the links in the README and the docs site.

Standard library only, so CI runs it without the API environment:
`uv run --no-project python tools/docs/check_links.py`.

A link passes when:
- a relative link names a file in this repository (not outside it, not in a private folder), and a
  `#anchor` on it names a heading of that Markdown file;
- an external http(s) link answers with a status below 400. A 429 is reported as a warning, not a
  failure. `--offline` skips external links.
"""

from __future__ import annotations

import argparse
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Iterable
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

REPO: Path = Path(__file__).resolve().parents[2]

# Git-excluded folders: a public page must never link into them.
PRIVATE_FOLDERS: tuple[str, ...] = (".planning", "notes")

FENCE = re.compile(r"^(```|~~~)")
INLINE_CODE = re.compile(r"`[^`]*`")
# `](target)` covers plain links, images and badges nested in links.
INLINE_TARGET = re.compile(r"\]\(\s*<?([^)\s>]+)>?(?:\s+\"[^\"]*\")?\s*\)")
REFERENCE_DEF = re.compile(r"^\s{0,3}\[[^\]]+\]:\s*<?(\S+?)>?(?:\s|$)")
HTML_HREF = re.compile(r"""href=["']([^"']+)["']""")
HEADING = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")
SCHEME = re.compile(r"^[a-z][a-z0-9+.-]*:", re.IGNORECASE)

USER_AGENT = "synapse-link-check"
TIMEOUT_SECONDS = 15.0
ATTEMPTS = 3


@dataclass(frozen=True)
class Problem:
    path: str
    line: int
    target: str
    message: str

    def __str__(self) -> str:
        return f"{self.path}:{self.line}: {self.target}: {self.message}"


def extract(text: str) -> list[tuple[int, str]]:
    """Every link target in a Markdown text with its line number. Fenced code and inline code
    spans hold no links, so they are skipped."""
    found: list[tuple[int, str]] = []
    in_fence = False
    for number, line in enumerate(text.splitlines(), start=1):
        if FENCE.match(line.lstrip()):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        visible = INLINE_CODE.sub("", line)
        found.extend((number, m.group(1)) for m in INLINE_TARGET.finditer(visible))
        reference = REFERENCE_DEF.match(visible)
        if reference:
            found.append((number, reference.group(1)))
        found.extend((number, m.group(1)) for m in HTML_HREF.finditer(visible))
    return found


def slugify(heading: str) -> str:
    """The anchor GitHub and MkDocs give a heading: lower case, punctuation dropped, spaces to
    hyphens."""
    text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", heading.strip().lower())
    kept = "".join(c for c in text if c.isalnum() or c in " -_")
    return kept.replace(" ", "-")


def headings(text: str) -> set[str]:
    """The anchors of a Markdown text. A repeated heading gets `-1`, `-2`, ... as GitHub does."""
    anchors: set[str] = set()
    seen: dict[str, int] = {}
    in_fence = False
    for line in text.splitlines():
        if FENCE.match(line.lstrip()):
            in_fence = not in_fence
            continue
        match = None if in_fence else HEADING.match(line)
        if not match:
            continue
        slug = slugify(match.group(2))
        count = seen.get(slug, 0)
        anchors.add(slug if count == 0 else f"{slug}-{count}")
        seen[slug] = count + 1
    return anchors


@lru_cache(maxsize=None)
def anchors_of(path: Path) -> frozenset[str]:
    return frozenset(headings(path.read_text(encoding="utf-8")))


def check_relative(source: Path, target: str, root: Path) -> str | None:
    """The problem with a link to a file of this repository, or None when it is fine."""
    path_part, _, anchor = target.partition("#")
    path_part = urllib.parse.unquote(path_part)
    resolved = (source.parent / path_part).resolve() if path_part else source.resolve()
    try:
        relative = resolved.relative_to(root.resolve())
    except ValueError:
        return "points outside the repository"
    if relative.parts and relative.parts[0] in PRIVATE_FOLDERS:
        return "points into a private folder"
    if not resolved.exists():
        return "target does not exist"
    if resolved.is_dir():
        return "points at a folder; link to a file"
    if anchor and resolved.suffix == ".md" and anchor not in anchors_of(resolved):
        return f"no heading for the anchor #{anchor}"
    return None


def _status(url: str, method: str) -> int:
    request = urllib.request.Request(url, method=method, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:
            return response.status
    except urllib.error.HTTPError as error:
        return error.code


def probe(url: str) -> tuple[int | None, str]:
    """The status of an external link, and a note when it could not be read at all."""
    last_error = ""
    for attempt in range(ATTEMPTS):
        try:
            status = _status(url, "HEAD")
            if status >= 400:  # some servers refuse HEAD; a GET says what a browser would see
                status = _status(url, "GET")
            return status, ""
        except (urllib.error.URLError, TimeoutError, OSError) as error:
            last_error = str(getattr(error, "reason", error))
            time.sleep(2 * (attempt + 1))
    return None, last_error


OWN_REPO: str = "https://github.com/atheeq2003/Synapse-Learning-Agent/"


def own_repo_path(target: str) -> str | None:
    """The path inside this repository that a GitHub `blob/main` or `tree/main` link names, with
    any anchor, or None for every other link."""
    for kind in ("blob/main/", "tree/main/"):
        prefix = OWN_REPO + kind
        if target.startswith(prefix):
            return kind[:4] + ":" + target[len(prefix):]
    return None


def check_own_repo(own: str, root: Path) -> str | None:
    """The problem with a GitHub link into this repository, or None. A `tree` link needs a folder;
    a `blob` link needs a file (and its anchor, as for any relative link)."""
    kind, _, rest = own.partition(":")
    if kind == "tree":
        folder = rest.partition("#")[0]
        return None if (root / folder).is_dir() else "folder does not exist in the repository"
    return check_relative(root / "index.md", rest, root)


def default_files(root: Path) -> list[Path]:
    return [root / "README.md", *sorted((root / "docs").rglob("*.md"))]


def check_files(files: Iterable[Path], root: Path, offline: bool) -> tuple[list[Problem], list[str]]:
    problems: list[Problem] = []
    warnings: list[str] = []
    external: dict[str, tuple[int | None, str]] = {}
    for source in files:
        display = source.resolve().relative_to(root.resolve()).as_posix()
        for number, target in extract(source.read_text(encoding="utf-8")):
            if target.startswith(("mailto:", "tel:")):
                continue
            own = own_repo_path(target)
            if own is not None:
                # A GitHub link into this repository is checked against the checkout, offline too.
                message = check_own_repo(own, root)
                if message:
                    problems.append(Problem(display, number, target, message))
                continue
            if target.startswith(("http://", "https://")):
                if offline:
                    continue
                if target not in external:
                    external[target] = probe(target)
                status, note = external[target]
                if status is None:
                    problems.append(Problem(display, number, target, f"unreachable ({note})"))
                elif status == 429:
                    warnings.append(f"{display}:{number}: {target}: rate limited (429), not counted")
                elif status >= 400:
                    problems.append(Problem(display, number, target, f"answered {status}"))
                continue
            if SCHEME.match(target):
                problems.append(Problem(display, number, target, "unsupported scheme"))
                continue
            message = check_relative(source, target, root)
            if message:
                problems.append(Problem(display, number, target, message))
    return problems, warnings


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--offline", action="store_true", help="skip external links")
    parser.add_argument("--root", type=Path, default=REPO, help="repository root")
    parser.add_argument("files", nargs="*", type=Path, help="Markdown files (default: README and docs/)")
    args = parser.parse_args(argv)
    root = args.root.resolve()
    files = [f.resolve() for f in args.files] if args.files else default_files(root)
    problems, warnings = check_files(files, root, args.offline)
    for warning in warnings:
        print(f"warning: {warning}")
    for problem in problems:
        print(f"error: {problem}")
    scope = "internal links only" if args.offline else "all links"
    print(f"{len(files)} files checked ({scope}): {len(problems)} problem(s), {len(warnings)} warning(s)")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
