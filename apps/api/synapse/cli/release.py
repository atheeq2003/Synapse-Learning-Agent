"""Release assets: the changelog written from the Conventional Commits since the previous release,
and the check that every asset a release attaches is present and valid.

The parsing and rendering are pure. Only `commits_between` and `previous_tag` read git.
"""

import json
import re
import subprocess
import sys
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path

TAG = re.compile(r"v(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)")
CONVENTIONAL = re.compile(
    r"^(?P<type>[a-z]+)(?:\((?P<scope>[^()\s]+)\))?(?P<breaking>!)?: (?P<description>\S.*)$"
)
BREAKING_FOOTER = re.compile(r"^BREAKING[ -]CHANGE: \S", re.MULTILINE)
RECORD_SEPARATOR = "\x1e"
FIELD_SEPARATOR = "\x1f"

# Sections in the order they appear in the changelog. Any other type lands in "Other changes".
SECTIONS: tuple[tuple[tuple[str, ...], str], ...] = (
    (("feat",), "Features"),
    (("fix",), "Bug fixes"),
    (("perf",), "Performance"),
    (("refactor",), "Refactoring"),
    (("docs",), "Documentation"),
    (("test",), "Tests"),
    (("build", "ci"), "Build and CI"),
    (("chore",), "Maintenance"),
)
OTHER = "Other changes"

# The files a release attaches, in the order the check reports them.
ASSETS = ("changelog.md", "sbom-api.cdx.json", "sbom-web.cdx.json", "eval-report.md")


class ReleaseError(Exception):
    """A release step could not be done; the message names the problem."""


@dataclass(frozen=True)
class Commit:
    sha: str
    subject: str
    body: str


@dataclass(frozen=True)
class Entry:
    kind: str
    scope: str | None
    description: str
    breaking: bool
    sha: str


def tag_version(tag: str) -> str:
    """`v1.2.3` -> `1.2.3`. Anything else is refused: the images and the release use this form."""
    if TAG.fullmatch(tag) is None:
        raise ReleaseError(f"the tag {tag!r} is not vMAJOR.MINOR.PATCH")
    return tag[1:]


def parse_commit(commit: Commit) -> Entry:
    """One commit as a changelog entry. A subject that is not Conventional still gets an entry."""
    match = CONVENTIONAL.match(commit.subject.strip())
    breaking_footer = BREAKING_FOOTER.search(commit.body) is not None
    short = commit.sha[:7]
    if match is None:
        return Entry("other", None, commit.subject.strip(), breaking_footer, short)
    return Entry(
        kind=match["type"],
        scope=match["scope"],
        description=match["description"].strip(),
        breaking=breaking_footer or match["breaking"] == "!",
        sha=short,
    )


def _line(entry: Entry) -> str:
    scope = f"**{entry.scope}:** " if entry.scope else ""
    return f"- {scope}{entry.description} (`{entry.sha}`)"


def render_changelog(tag: str, commits: Sequence[Commit], previous: str | None) -> str:
    """The changelog for one release: breaking changes first, then one section per commit type."""
    version = tag_version(tag)
    entries = [parse_commit(commit) for commit in commits]
    lines = [f"# Synapse {version}", ""]
    since = f"since {previous}" if previous else "from the first commit"
    lines += [f"Changes {since}.", ""]

    breaking = [entry for entry in entries if entry.breaking]
    if breaking:
        lines += ["## Breaking changes", ""]
        lines += [_line(entry) for entry in breaking] + [""]

    titles = [title for _, title in SECTIONS] + [OTHER]
    groups: dict[str, list[Entry]] = {title: [] for title in titles}
    for entry in entries:
        groups[_section_title(entry.kind)].append(entry)

    for title in titles:
        if not groups[title]:
            continue
        lines += [f"## {title}", ""]
        lines += [_line(entry) for entry in groups[title]] + [""]
    if not entries:
        lines += ["No commits in this release.", ""]
    return "\n".join(lines)


def _section_title(kind: str) -> str:
    for kinds, title in SECTIONS:
        if kind in kinds:
            return title
    return OTHER


def previous_tag(tag: str, repo: Path | None = None) -> str | None:
    """The release before `tag`: the highest vMAJOR.MINOR.PATCH tag reachable from its parent."""
    result = _git(["tag", "--merged", f"{tag}^", "--list", "v*", "--sort=-v:refname"], repo)
    if result.returncode != 0:
        return None
    for name in result.stdout.split():
        if TAG.fullmatch(name):
            return name
    return None


def commits_between(tag: str, previous: str | None, repo: Path | None = None) -> list[Commit]:
    """The commits in `previous..tag` (or all of `tag` when there is no previous release), without
    merge commits: each change is listed once, by its own commit."""
    revision = f"{previous}..{tag}" if previous else tag
    result = _git(
        [
            "log",
            "--no-merges",
            f"--format=%H{FIELD_SEPARATOR}%s{FIELD_SEPARATOR}%b{RECORD_SEPARATOR}",
            revision,
        ],
        repo,
    )
    if result.returncode != 0:
        raise ReleaseError(f"git could not list the commits up to {tag}: {result.stderr.strip()}")
    commits: list[Commit] = []
    for record in result.stdout.split(RECORD_SEPARATOR):
        fields = record.strip("\n").split(FIELD_SEPARATOR)
        if len(fields) == 3 and fields[0]:
            commits.append(Commit(sha=fields[0], subject=fields[1], body=fields[2]))
    return commits


def _git(args: Iterable[str], repo: Path | None) -> subprocess.CompletedProcess[str]:
    # Fixed arguments, no shell: the only input is a tag this module has already checked.
    return subprocess.run(  # noqa: S603
        ["git", *args],  # noqa: S607
        cwd=repo,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )


def asset_problems(directory: Path) -> list[str]:
    """Every reason the release assets in `directory` are not ready to attach. Empty when all four
    are present, non-empty and well formed."""
    problems: list[str] = []
    for name in ASSETS:
        path = directory / name
        if not path.is_file():
            problems.append(f"{name}: missing")
            continue
        if path.stat().st_size == 0:
            problems.append(f"{name}: empty")
            continue
        if name.endswith(".cdx.json"):
            problems += _sbom_problems(name, path)
    return problems


def _sbom_problems(name: str, path: Path) -> list[str]:
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return [f"{name}: not JSON"]
    if not isinstance(document, dict) or document.get("bomFormat") != "CycloneDX":
        return [f"{name}: not a CycloneDX document"]
    if not document.get("specVersion"):
        return [f"{name}: no specVersion"]
    if not isinstance(document.get("components", []), list):
        return [f"{name}: components is not a list"]
    return []


def run_changelog(tag: str, out: Path, repo: Path | None = None) -> int:
    try:
        tag_version(tag)  # refuses anything that is not vMAJOR.MINOR.PATCH
        previous = previous_tag(tag, repo)
        commits = commits_between(tag, previous, repo)
    except ReleaseError as error:
        sys.stderr.write(f"release changelog: {error}\n")
        return 1
    out.write_text(render_changelog(tag, commits, previous), encoding="utf-8", newline="\n")
    print(f"wrote the changelog for {tag} ({len(commits)} commits) to {out}")
    return 0


def run_check(directory: Path) -> int:
    problems = asset_problems(directory)
    if problems:
        for problem in problems:
            sys.stderr.write(f"release check: {problem}\n")
        return 1
    print(f"all {len(ASSETS)} release assets are present and valid in {directory}")
    return 0
