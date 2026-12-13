import shutil
import subprocess
import sysconfig
from pathlib import Path

import pytest
from sqlalchemy.exc import DBAPIError

from synapse.cli.main import main
from synapse.learning.rescore import Outcome
from synapse.platform import roles
from synapse.platform.settings import Settings, SettingsError

APP = "postgresql+asyncpg://synapse_app:canary-app@localhost/synapse"
MIGRATE = "postgresql+asyncpg://synapse_migrate:canary-migrate@localhost/synapse"
ADMIN = "postgresql+asyncpg://postgres:canary-admin@localhost/synapse"


@pytest.fixture
def full_env(env: pytest.MonkeyPatch) -> pytest.MonkeyPatch:
    env.setenv("DATABASE_URL", APP)
    env.setenv("MIGRATE_DATABASE_URL", MIGRATE)
    env.setenv("ADMIN_DATABASE_URL", ADMIN)
    return env


def run_failing(capsys: pytest.CaptureFixture[str]) -> str:
    assert main(["roles", "bootstrap"]) == 1
    captured = capsys.readouterr()
    lines = captured.err.splitlines()
    assert len(lines) == 1, lines
    assert "canary" not in captured.err + captured.out
    return lines[0]


@pytest.mark.parametrize("name", ["ADMIN_DATABASE_URL", "MIGRATE_DATABASE_URL"])
def test_bootstrap_without_url_names_it(
    full_env: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], name: str
) -> None:
    full_env.delenv(name)
    assert run_failing(capsys) == f"Missing setting {name}. See .env.example."


@pytest.mark.parametrize(
    ("name", "url", "role"),
    [
        ("DATABASE_URL", ADMIN, "synapse_app"),
        ("DATABASE_URL", MIGRATE, "synapse_app"),
        ("MIGRATE_DATABASE_URL", APP, "synapse_migrate"),
        ("MIGRATE_DATABASE_URL", ADMIN, "synapse_migrate"),
    ],
)
def test_bootstrap_rejects_url_for_another_role(
    full_env: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    name: str,
    url: str,
    role: str,
) -> None:
    full_env.setenv(name, url)
    assert run_failing(capsys) == (
        f"Cannot start: invalid settings: {name} (must connect as {role}). See .env.example."
    )


def test_bootstrap_with_unparsable_admin_url_names_it(
    full_env: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    full_env.setenv("ADMIN_DATABASE_URL", "postgresql+asyncpg://postgres:canary@host:54x2/db")
    assert run_failing(capsys) == (
        "Cannot start: invalid settings: ADMIN_DATABASE_URL. See .env.example."
    )


def test_bootstrap_rejects_url_without_password(
    full_env: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    full_env.setenv("DATABASE_URL", "postgresql+asyncpg://synapse_app@localhost/synapse")
    assert run_failing(capsys) == "DATABASE_URL has no password. See .env.example."


def test_bootstrap_reports_invalid_settings(
    full_env: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    full_env.delenv("INSTANCE_MODE")
    assert "INSTANCE_MODE" in run_failing(capsys)


def test_unparsable_url_is_named_without_value() -> None:
    with pytest.raises(SettingsError) as caught:
        roles.role_login("postgresql+asyncpg://canary:pw@host:notaport/db", "DATABASE_URL", "x")
    assert str(caught.value) == "Invalid setting DATABASE_URL. See .env.example."
    assert caught.value.__cause__ is None
    assert caught.value.__context__ is None


def test_bootstrap_success_prints_one_line(
    full_env: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    seen: list[Settings] = []

    async def fake_bootstrap(settings: Settings) -> None:
        seen.append(settings)

    audited: list[str] = []

    async def fake_record(url: str) -> None:
        audited.append(url)

    full_env.setattr("synapse.cli.main.bootstrap_roles", fake_bootstrap)
    full_env.setattr("synapse.cli.main._record_bootstrap", fake_record)
    assert main(["roles", "bootstrap"]) == 0
    assert len(seen) == 1
    assert len(audited) == 1
    assert capsys.readouterr().out.splitlines() == [
        "Roles synapse_app, synapse_migrate and synapse_content are ready."
    ]


class InvalidPasswordError(Exception):
    pass


@pytest.mark.parametrize(
    ("error", "name"),
    [
        (
            DBAPIError(
                "ALTER ROLE synapse_app PASSWORD 'canary-app'",
                None,
                InvalidPasswordError("canary-app"),
            ),
            "InvalidPasswordError",
        ),
        (ConnectionRefusedError("canary-app at host"), "ConnectionRefusedError"),
    ],
)
def test_bootstrap_database_failure_hides_its_text(
    full_env: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    error: Exception,
    name: str,
) -> None:
    async def failing_bootstrap(settings: Settings) -> None:
        raise error

    full_env.setattr("synapse.cli.main.bootstrap_roles", failing_bootstrap)
    assert run_failing(capsys) == f"Roles bootstrap failed: {name}."


@pytest.mark.parametrize("argv", [[], ["roles"], ["roles", "drop"], ["users"]])
def test_unknown_command_is_a_usage_error(argv: list[str]) -> None:
    with pytest.raises(SystemExit) as caught:
        main(argv)
    assert caught.value.code == 2


def test_console_script_runs() -> None:
    executable = shutil.which("synapse", path=sysconfig.get_path("scripts"))
    assert executable is not None, "the synapse console script is not installed"
    result = subprocess.run(
        [executable, "--help"], capture_output=True, text=True, encoding="utf-8", check=False
    )
    assert result.returncode == 0, result.stderr
    assert "roles" in result.stdout


def test_delete_user_without_url_names_the_setting(
    env: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    env.delenv("MIGRATE_DATABASE_URL", raising=False)
    assert main(["maint", "delete-user", "--email", "a@b.c"]) == 1
    assert capsys.readouterr().err.splitlines() == [
        "Missing setting MIGRATE_DATABASE_URL. See .env.example."
    ]


def test_delete_user_rejects_another_role_without_echoing_it(
    env: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    env.setenv("MIGRATE_DATABASE_URL", APP)
    assert main(["maint", "delete-user", "--email", "a@b.c"]) == 1
    captured = capsys.readouterr()
    assert captured.err.splitlines() == [
        "MIGRATE_DATABASE_URL must connect as synapse_migrate. See .env.example."
    ]
    assert "canary" not in captured.err + captured.out


@pytest.mark.parametrize(("count", "line"), [(1, "Deleted 1 user."), (0, "Deleted 0 users.")])
def test_delete_user_reports_the_count_and_not_the_email(
    env: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], count: int, line: str
) -> None:
    async def fake_delete(url: str, email: str) -> int:
        return count

    env.setenv("MIGRATE_DATABASE_URL", MIGRATE)
    env.setattr("synapse.cli.main.delete_user", fake_delete)
    assert main(["maint", "delete-user", "--email", "someone@example.com"]) == 0
    captured = capsys.readouterr()
    assert captured.out.splitlines() == [line]
    assert "someone" not in captured.out + captured.err


def test_delete_user_database_failure_hides_its_text(
    env: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    async def failing(url: str, email: str) -> int:
        raise ConnectionRefusedError("canary-migrate at host")

    env.setenv("MIGRATE_DATABASE_URL", MIGRATE)
    env.setattr("synapse.cli.main.delete_user", failing)
    assert main(["maint", "delete-user", "--email", "a@b.c"]) == 1
    captured = capsys.readouterr()
    assert captured.err.splitlines() == ["Delete failed: ConnectionRefusedError."]
    assert "canary" not in captured.err + captured.out


def test_rescore_takes_repeated_concept_ids_and_none_means_everyone() -> None:
    from uuid import UUID

    from synapse.cli.main import _parser

    scoped = _parser().parse_args(
        ["rescore", "--concept", str(UUID(int=1)), "--concept", str(UUID(int=2))]
    )
    assert scoped.concept == [UUID(int=1), UUID(int=2)]
    assert _parser().parse_args(["rescore"]).concept is None


def test_questions_retract_needs_a_question_id(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as refused:
        main(["questions", "retract", "not-an-id"])
    assert refused.value.code == 2
    assert "invalid UUID value" in capsys.readouterr().err


def test_questions_retract_says_what_is_missing(
    env: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # Without the content database URL the command names the setting and stops before any write.
    env.delenv("CONTENT_DATABASE_URL", raising=False)
    assert main(["questions", "retract", "00000000-0000-4000-8000-000000000001"]) == 1
    assert "CONTENT_DATABASE_URL" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("status", "first_line"),
    [
        ("done", "Rescore done: 4 learner(s) replayed."),
        ("skipped", "Rescore skipped: this config_version and scope were already rescored."),
    ],
)
def test_rescore_prints_the_count_for_the_release_notes(
    env: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    status: str,
    first_line: str,
) -> None:
    async def ran(url: str, rules: object, concepts: object) -> Outcome:
        return Outcome(status, users_done=4, known_not_learned=7)  # type: ignore[arg-type]

    env.setenv("MAINT_DATABASE_URL", "postgresql+asyncpg://synapse_maint:pw@localhost:5432/synapse")
    env.setattr("synapse.cli.main._run_rescore", ran)
    assert main(["rescore"]) == 0
    assert capsys.readouterr().out.splitlines() == [
        first_line,
        "7 concept(s) that were known before mastery scores are not Learned now and are back on"
        " the path.",
    ]


def test_config_check_passes_with_complete_settings(
    env: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["config", "check"]) == 0
    assert capsys.readouterr().out.strip() == "Settings are complete."


def test_config_check_names_a_missing_setting(
    env: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    env.delenv("USER_REF_SECRET")
    assert main(["config", "check"]) == 1
    captured = capsys.readouterr()
    assert "USER_REF_SECRET" in captured.err
    assert "canary" not in captured.err + captured.out


def test_reset_password_and_reapply_are_in_the_parser() -> None:
    from synapse.cli.main import _parser

    parser = _parser()
    reset = parser.parse_args(["users", "reset-password", "--email", "a@example.com"])
    assert (reset.group, reset.action, reset.email) == ("users", "reset-password", "a@example.com")
    reapply = parser.parse_args(["maint", "reapply-deletions", "--tombstones", "-"])
    assert (reapply.group, reapply.action, reapply.tombstones) == (
        "maint",
        "reapply-deletions",
        "-",
    )


@pytest.mark.parametrize("argv", [["users", "reset-password"], ["maint", "reapply-deletions"]])
def test_new_commands_name_their_required_argument(
    argv: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit):
        main(argv)
    assert "required" in capsys.readouterr().err


class FakeInput:
    """Stands in for standard input: a terminal or a pipe, with a line of text."""

    def __init__(self, text: str, *, tty: bool) -> None:
        self._text = text
        self._tty = tty

    def isatty(self) -> bool:
        return self._tty

    def readline(self) -> str:
        return self._text


def test_password_is_read_without_echo_from_a_terminal() -> None:
    from synapse.cli.accounts import read_new_password

    asked: list[str] = []

    def prompt(text: str) -> str:
        asked.append(text)
        return "typed-at-the-terminal"

    password = read_new_password(FakeInput("ignored", tty=True), prompt=prompt)
    assert password == "typed-at-the-terminal"
    assert len(asked) == 1 and "New password" in asked[0]


def test_password_is_the_first_line_of_a_pipe() -> None:
    from synapse.cli.accounts import read_new_password

    def no_prompt(text: str) -> str:  # pragma: no cover - a pipe never prompts
        raise AssertionError("a pipe must not prompt")

    password = read_new_password(FakeInput("piped-password-1\r\n", tty=False), prompt=no_prompt)
    assert password == "piped-password-1"


def test_reset_refuses_a_short_password_before_touching_the_database(
    env: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from synapse.cli.accounts import reset_password

    env.setenv("MIGRATE_DATABASE_URL", MIGRATE)
    assert reset_password("a@example.com", password="too-short") == 1  # noqa: S106
    captured = capsys.readouterr()
    assert "12 to 128 characters" in captured.err
    assert "too-short" not in captured.err + captured.out


def test_reapply_refuses_a_bad_list_and_names_the_line(
    env: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from synapse.cli.accounts import reapply_deletions

    assert reapply_deletions("nope\n") == 1
    captured = capsys.readouterr()
    assert captured.err.strip() == "line 1 is not a user reference"
    assert "nope" not in captured.err


def test_reapply_reads_the_tombstone_file_it_is_given(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from synapse.cli import accounts

    listing = tmp_path / "tombstones.txt"
    listing.write_text(f"{'a' * 64}\n", encoding="utf-8")
    passed: list[str] = []

    def fake(text: str) -> int:
        passed.append(text)
        return 0

    monkeypatch.setattr(accounts, "reapply_deletions", fake)
    assert main(["maint", "reapply-deletions", "--tombstones", str(listing)]) == 0
    assert passed == [f"{'a' * 64}\n"]


def test_an_unreadable_tombstone_file_is_named_and_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    missing = tmp_path / "missing.txt"
    assert main(["maint", "reapply-deletions", "--tombstones", str(missing)]) == 1
    assert "Cannot read the tombstone list" in capsys.readouterr().err


def test_users_reset_password_reads_the_password_and_passes_the_email(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from synapse.cli import accounts

    calls: list[tuple[str, str]] = []

    def fake_reset(email: str, *, password: str) -> int:
        calls.append((email, password))
        return 0

    monkeypatch.setattr(accounts, "read_new_password", lambda stdin: "piped-password-1")
    monkeypatch.setattr(accounts, "reset_password", fake_reset)
    assert main(["users", "reset-password", "--email", "a@example.com"]) == 0
    assert calls == [("a@example.com", "piped-password-1")]
