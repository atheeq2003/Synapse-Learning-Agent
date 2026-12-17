"""The release assets: the changelog from Conventional Commits, the asset check, and the release
workflow's gates. The git cases run against a throwaway repository built in the test."""

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

from synapse.cli import main as cli
from synapse.cli import release
from synapse.cli.release import Commit, ReleaseError

ROOT = Path(__file__).resolve().parents[4]
WORKFLOW = ROOT / ".github" / "workflows" / "release.yml"
CODEQL = ROOT / ".github" / "workflows" / "codeql.yml"


def _sbom(**extra: Any) -> str:
    document: dict[str, Any] = {"bomFormat": "CycloneDX", "specVersion": "1.6", "components": []}
    document.update(extra)
    return json.dumps(document)


def _write_assets(directory: Path) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "changelog.md").write_text("# Synapse 1.2.3\n", encoding="utf-8")
    (directory / "eval-report.md").write_text("# Eval report\n", encoding="utf-8")
    (directory / "sbom-api.cdx.json").write_text(_sbom(), encoding="utf-8")
    (directory / "sbom-web.cdx.json").write_text(_sbom(), encoding="utf-8")


@pytest.mark.parametrize("tag", ["v1.2.3", "v0.0.1", "v10.20.30"])
def test_a_semver_tag_gives_its_version(tag: str) -> None:
    assert release.tag_version(tag) == tag[1:]


@pytest.mark.parametrize(
    "tag", ["1.2.3", "v1.2", "v1.2.3-rc.1", "v01.2.3", "v1.2.3.4", "release-1.2.3", "v1.2.3\n"]
)
def test_anything_but_vmajor_minor_patch_is_refused(tag: str) -> None:
    with pytest.raises(ReleaseError):
        release.tag_version(tag)


def test_a_conventional_subject_is_split_into_type_scope_and_description() -> None:
    entry = release.parse_commit(Commit("a" * 40, "feat(learning): add the review queue", ""))
    assert (entry.kind, entry.scope, entry.description, entry.breaking) == (
        "feat",
        "learning",
        "add the review queue",
        False,
    )
    assert entry.sha == "a" * 7


def test_a_bang_or_a_breaking_footer_marks_a_breaking_change() -> None:
    bang = release.parse_commit(Commit("b" * 40, "refactor!: drop the v0 export", ""))
    footer = release.parse_commit(
        Commit("c" * 40, "fix: rename the setting", "Details.\n\nBREAKING CHANGE: the name moved")
    )
    assert bang.breaking is True
    assert footer.breaking is True


def test_a_subject_that_is_not_conventional_is_still_listed() -> None:
    entry = release.parse_commit(Commit("d" * 40, "Update the readme", ""))
    assert entry.kind == "other"
    assert entry.description == "Update the readme"


def test_the_changelog_groups_by_type_and_puts_breaking_changes_first() -> None:
    commits = [
        Commit("1" * 40, "docs: explain the release", ""),
        Commit("2" * 40, "fix(web): keep the cursor", ""),
        Commit("3" * 40, "feat!: remove the old route", ""),
        Commit("4" * 40, "feat(graph): show the path", ""),
        Commit("5" * 40, "wip stuff", ""),
    ]
    text = release.render_changelog("v1.2.3", commits, previous="v1.2.2")

    assert text.startswith("# Synapse 1.2.3\n")
    assert "Changes since v1.2.2." in text
    order = [
        "## Breaking changes",
        "## Features",
        "## Bug fixes",
        "## Documentation",
        "## Other changes",
    ]
    positions = [text.index(heading) for heading in order]
    assert positions == sorted(positions)
    assert "- **graph:** show the path (`4444444`)" in text
    assert "- remove the old route (`3333333`)" in text
    assert "- wip stuff (`5555555`)" in text


def test_a_release_with_no_commits_says_so_and_names_no_empty_section() -> None:
    text = release.render_changelog("v0.1.0", [], previous=None)
    assert "from the first commit" in text
    assert "No commits in this release." in text
    assert "## " not in text.replace("## Other changes", "")


def test_a_complete_set_of_assets_has_no_problems(tmp_path: Path) -> None:
    _write_assets(tmp_path)
    assert release.asset_problems(tmp_path) == []


def test_a_missing_asset_is_named(tmp_path: Path) -> None:
    _write_assets(tmp_path)
    (tmp_path / "eval-report.md").unlink()
    assert release.asset_problems(tmp_path) == ["eval-report.md: missing"]


def test_an_empty_asset_is_named(tmp_path: Path) -> None:
    _write_assets(tmp_path)
    (tmp_path / "changelog.md").write_text("", encoding="utf-8")
    assert release.asset_problems(tmp_path) == ["changelog.md: empty"]


@pytest.mark.parametrize(
    ("content", "problem"),
    [
        ("{not json", "not JSON"),
        (json.dumps({"bomFormat": "SPDX"}), "not a CycloneDX document"),
        (json.dumps({"bomFormat": "CycloneDX"}), "no specVersion"),
        (_sbom(components="none"), "components is not a list"),
        ("[]", "not a CycloneDX document"),
    ],
)
def test_a_malformed_sbom_is_refused(tmp_path: Path, content: str, problem: str) -> None:
    _write_assets(tmp_path)
    (tmp_path / "sbom-web.cdx.json").write_text(content, encoding="utf-8")
    assert release.asset_problems(tmp_path) == [f"sbom-web.cdx.json: {problem}"]


def test_the_check_command_exits_non_zero_when_an_asset_is_missing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _write_assets(tmp_path)
    assert cli.main(["release", "check", "--dir", str(tmp_path)]) == 0
    (tmp_path / "sbom-api.cdx.json").unlink()
    assert cli.main(["release", "check", "--dir", str(tmp_path)]) == 1
    assert "sbom-api.cdx.json: missing" in capsys.readouterr().err


def _git(repo: Path, *args: str) -> str:
    # Fixed arguments, in a throwaway repository.
    result = subprocess.run(
        [  # noqa: S607
            "git",
            "-c",
            "user.name=Test Author",
            "-c",
            "user.email=test@example.invalid",
            "-c",
            "commit.gpgsign=false",
            "-c",
            "tag.gpgsign=false",
            *args,
        ],
        cwd=repo,
        capture_output=True,
        text=True,
        check=True,
    )
    return result.stdout


def _commit(repo: Path, name: str, subject: str) -> None:
    (repo / name).write_text(subject, encoding="utf-8")
    _git(repo, "add", name)
    _git(repo, "commit", "-q", "-m", subject)


@pytest.fixture
def history(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    _commit(repo, "a.txt", "feat: first thing")
    _git(repo, "tag", "v0.1.0")
    _commit(repo, "b.txt", "fix(graph): second thing")
    _commit(repo, "c.txt", "docs: third thing")
    _git(repo, "checkout", "-q", "-b", "side")
    _commit(repo, "d.txt", "feat: side thing")
    _git(repo, "checkout", "-q", "-")
    _git(repo, "merge", "-q", "--no-ff", "-m", "Merge pull request #9", "side")
    _git(repo, "tag", "v0.2.0")
    _commit(repo, "e.txt", "feat: not yet released")
    return repo


def test_the_previous_release_is_the_highest_semver_tag_before_this_one(history: Path) -> None:
    assert release.previous_tag("v0.2.0", history) == "v0.1.0"
    assert release.previous_tag("v0.1.0", history) is None


def test_the_changelog_lists_only_the_commits_since_the_previous_release(history: Path) -> None:
    commits = release.commits_between("v0.2.0", "v0.1.0", history)
    subjects = sorted(commit.subject for commit in commits)
    # The merge commit is left out; the side branch's commit is listed once, by its own subject.
    assert subjects == ["docs: third thing", "feat: side thing", "fix(graph): second thing"]


def test_the_changelog_command_writes_the_file(
    history: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(history)
    out = tmp_path / "changelog.md"
    assert cli.main(["release", "changelog", "--tag", "v0.2.0", "--out", str(out)]) == 0
    text = out.read_text(encoding="utf-8")
    assert "Changes since v0.1.0." in text
    assert "- **graph:** second thing" in text
    assert "not yet released" not in text


def test_the_changelog_command_refuses_a_bad_tag(
    history: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(history)
    assert cli.main(["release", "changelog", "--tag", "1.0", "--out", str(tmp_path / "x")]) == 1


def _workflow() -> dict[str, Any]:
    data: dict[str, Any] = yaml.safe_load(WORKFLOW.read_text("utf-8"))
    return data


def _triggers(data: dict[str, Any]) -> Any:
    # PyYAML reads the bare key `on` as the boolean True.
    triggers: dict[Any, Any] = {**data}
    return triggers.get("on", triggers.get(True))


def test_the_workflow_runs_on_a_version_tag_and_can_be_rehearsed_by_hand() -> None:
    data = _workflow()
    triggers = _triggers(data)
    assert triggers["push"]["tags"] == ["v*.*.*"]
    dry_run = triggers["workflow_dispatch"]["inputs"]["dry_run"]
    assert dry_run["type"] == "boolean"
    assert dry_run["default"] is True


def test_the_release_job_waits_for_the_images_and_the_codeql_gate() -> None:
    jobs = _workflow()["jobs"]
    assert set(jobs["release"]["needs"]) == {"prepare", "images", "codeql"}
    assert set(jobs["images"]["needs"]) == {"prepare", "codeql", "load-test"}


def test_the_load_test_gates_a_publishing_run_and_a_rehearsal_skips_it() -> None:
    jobs = _workflow()["jobs"]
    gate = jobs["load-test"]
    assert gate["uses"] == "./.github/workflows/load-test.yml"
    assert "publish == 'true'" in gate["if"]
    # A skipped gate lets the images build, a failed one does not.
    assert "skipped" in jobs["images"]["if"]
    assert "success" in jobs["images"]["if"]


def test_the_release_refuses_to_attach_anything_until_all_four_assets_check_out() -> None:
    steps = _workflow()["jobs"]["release"]["steps"]
    commands = [step.get("run", "") for step in steps]
    check = next(i for i, run in enumerate(commands) if "synapse release check" in run)
    publish = next(i for i, step in enumerate(steps) if "gh release create" in step.get("run", ""))
    assert check < publish


def test_publishing_happens_only_when_the_run_is_not_a_rehearsal() -> None:
    jobs = _workflow()["jobs"]
    publish = next(
        step for step in jobs["release"]["steps"] if "gh release create" in step.get("run", "")
    )
    push = next(
        step
        for step in jobs["images"]["steps"]
        if step.get("run") == 'docker push "$IMAGE:$VERSION"'
    )
    assert "needs.prepare.outputs.publish == 'true'" in publish["if"]
    assert "needs.prepare.outputs.publish == 'true'" in push["if"]


def test_the_images_are_named_by_semver_in_the_owners_registry() -> None:
    jobs = _workflow()["jobs"]
    images = {entry["image"] for entry in jobs["images"]["strategy"]["matrix"]["include"]}
    assert images == {"synapse-api", "synapse-web"}
    env = jobs["images"]["env"]
    assert env["IMAGE"] == "ghcr.io/${{ needs.prepare.outputs.image_owner }}/${{ matrix.image }}"
    assert env["VERSION"] == "${{ needs.prepare.outputs.version }}"


def test_trivy_fails_the_image_on_a_critical_finding_with_a_fix() -> None:
    steps = _workflow()["jobs"]["images"]["steps"]
    gate = next(
        step for step in steps if step.get("name") == "Fail on a critical vulnerability with a fix"
    )
    assert gate["with"]["severity"] == "CRITICAL"
    assert gate["with"]["exit-code"] == "1"
    assert gate["with"]["ignore-unfixed"] is True


def test_each_image_gets_its_own_cyclonedx_sbom_that_is_attached() -> None:
    jobs = _workflow()["jobs"]
    sbom = next(
        step
        for step in jobs["images"]["steps"]
        if step.get("with", {}).get("format") == "cyclonedx"
    )
    assert sbom["with"]["output"] == "${{ runner.temp }}/assets/${{ matrix.sbom }}"
    matrix = {entry["sbom"] for entry in jobs["images"]["strategy"]["matrix"]["include"]}
    assert matrix == {"sbom-api.cdx.json", "sbom-web.cdx.json"}
    release_step = next(
        step for step in jobs["release"]["steps"] if step.get("name") == "Collect the four assets"
    )
    assert release_step["with"]["pattern"] == "asset-*"


def test_the_asset_folder_is_made_on_the_image_runner_before_the_sbom_is_written() -> None:
    steps = _workflow()["jobs"]["images"]["steps"]
    make = next(
        i
        for i, step in enumerate(steps)
        if "mkdir -p" in step.get("run", "") and "assets" in step.get("run", "")
    )
    sbom = next(
        i for i, step in enumerate(steps) if step.get("with", {}).get("format") == "cyclonedx"
    )
    assert make < sbom


def test_a_published_web_image_refuses_to_build_without_the_hosted_api_address() -> None:
    steps = _workflow()["jobs"]["images"]["steps"]
    guard = next(step for step in steps if step.get("name", "").startswith("Refuse to publish"))
    assert "needs.prepare.outputs.publish == 'true'" in guard["if"]
    assert "matrix.image == 'synapse-web'" in guard["if"]
    assert "vars.RELEASE_API_BASE_URL == ''" in guard["if"]
    assert "exit 1" in guard["run"]


def test_the_workflow_produces_every_asset_the_check_expects() -> None:
    text = WORKFLOW.read_text("utf-8")
    for name in release.ASSETS:
        assert name in text


def test_the_codeql_gate_fails_on_an_open_critical_alert_on_the_tag() -> None:
    steps = _workflow()["jobs"]["codeql"]["steps"]
    alert = next(step for step in steps if step["name"] == "Fail on an open critical CodeQL alert")
    assert 'security_severity_level == "critical"' in alert["run"]
    assert "state=open" in alert["run"]


def test_codeql_also_analyses_the_version_tags_the_release_reads() -> None:
    data: dict[str, Any] = yaml.safe_load(CODEQL.read_text("utf-8"))
    push = _triggers(data)["push"]
    assert push["tags"] == ["v*.*.*"]
    assert push["branches"] == ["main"]
