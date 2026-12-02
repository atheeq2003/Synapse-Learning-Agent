import shutil
import subprocess
from pathlib import Path

import pytest

from synapse.cli.main import main
from synapse.platform.llm.prompt_check import PromptCheckError, changed_prompt_files, check_prompts
from tests.llm import write_prompt

GIT = shutil.which("git")
pytestmark = pytest.mark.skipif(GIT is None, reason="git is not installed")


def git(repo: Path, *args: str) -> None:
    assert GIT is not None
    subprocess.run(
        [GIT, "-c", "user.name=t", "-c", "user.email=t@example.test", *args],
        cwd=repo,
        check=True,
        capture_output=True,
    )


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """A repository on `main` holding prompts greet v1 and ask v1, with a branch `work`."""
    git(tmp_path, "init", "-b", "main")
    root = tmp_path / "prompts"
    write_prompt(root, "greet", 1, "Hello.")
    write_prompt(root, "ask", 1, "Ask.")
    (root / "README.md").write_text("notes\n", encoding="utf-8")
    git(tmp_path, "add", ".")
    git(tmp_path, "commit", "-m", "first")
    git(tmp_path, "checkout", "-b", "work")
    return root


def commit(repo: Path, message: str = "change") -> None:
    git(repo.parent, "add", "-A")
    git(repo.parent, "commit", "-m", message)


def test_a_new_version_passes(repo: Path) -> None:
    write_prompt(repo, "greet", 2, "Hello again.")
    write_prompt(repo, "fresh", 1, "New prompt.")
    commit(repo)
    assert check_prompts(repo, base="main") == []


def test_an_edited_version_fails_and_names_the_file(repo: Path) -> None:
    write_prompt(repo, "greet", 1, "Hello, edited.")
    commit(repo)
    assert check_prompts(repo, base="main") == [
        "greet/v1.md: an existing prompt version was changed; add a new version instead"
    ]


def test_a_deleted_version_fails(repo: Path) -> None:
    (repo / "ask" / "v1.md").unlink()
    commit(repo)
    assert changed_prompt_files(repo, "main") == ["ask/v1.md"]


def test_a_renamed_version_fails(repo: Path) -> None:
    shutil.move(repo / "ask" / "v1.md", repo / "ask" / "v2.md")
    (repo / "ask" / "v2.md").write_text(
        (repo / "ask" / "v2.md").read_text(encoding="utf-8").replace("version: 1", "version: 2"),
        encoding="utf-8",
    )
    commit(repo)
    assert "ask/v1.md" in changed_prompt_files(repo, "main")


def test_other_files_in_the_folder_may_change(repo: Path) -> None:
    (repo / "README.md").write_text("changed notes\n", encoding="utf-8")
    commit(repo)
    assert check_prompts(repo, base="main") == []


def test_an_unknown_base_cannot_be_checked(repo: Path) -> None:
    with pytest.raises(PromptCheckError, match="cannot compare with nope"):
        changed_prompt_files(repo, "nope")


def test_a_base_that_looks_like_an_option_is_refused(repo: Path) -> None:
    with pytest.raises(PromptCheckError, match="branch, tag or commit"):
        changed_prompt_files(repo, "--output=x")


def test_the_command_exits_one_on_an_edit_and_zero_on_an_addition(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr("synapse.platform.llm.prompt_check.DEFAULT_ROOT", repo)
    monkeypatch.setattr(
        "synapse.cli.main.check_prompts",
        lambda base: check_prompts(repo, base=base),
    )
    write_prompt(repo, "greet", 2, "Hello again.")
    commit(repo)
    assert main(["prompts", "check", "--base", "main"]) == 0
    assert "Prompt files are fine." in capsys.readouterr().out
    write_prompt(repo, "greet", 1, "Hello, edited.")
    commit(repo)
    assert main(["prompts", "check", "--base", "main"]) == 1
    assert "greet/v1.md" in capsys.readouterr().err
    assert main(["prompts", "check", "--base", "nope"]) == 2
    assert "cannot compare with nope" in capsys.readouterr().err
    assert main(["prompts", "check", "--skip-history"]) == 0
