"""Backup and restore of the compose stack, run for real through the scripts in infra/compose.

The test signs two accounts up, deletes one, and takes a backup from before that deletion. A
restore of that backup brings the deleted account back; the tombstone list taken after the
deletion must delete it again, and the other account must come back intact.

Needs a running Docker engine: set SYNAPSE_COMPOSE_TEST=1 (CI sets it in the backup-restore job).
"""

import os
import subprocess
import time
import urllib.error
import urllib.request
from pathlib import Path
from uuid import uuid4

import pytest

from synapse.cli import smoke
from tests.compose.test_stack import (
    API,
    LIVE,
    ROOT,
    UP_TIMEOUT_SECONDS,
    Browser,
    compose,
    save_stack_logs,
    write_env,
)

SCRIPTS = ROOT / "infra" / "compose"
TOMBSTONE_WAIT_SECONDS = 300
ALICE = "backup-alice@example.com"
BOB = "backup-bob@example.com"
PASSWORD = "backup-restore-password-1"
USERS_BY_EMAIL = "SELECT count(*) FROM users WHERE email = :'email'"

pytestmark = pytest.mark.skipif(
    not LIVE, reason="set SYNAPSE_COMPOSE_TEST=1 with a running Docker engine"
)


def run_script(name: str, *args: str, project: str, env_file: Path) -> str:
    """Run one of the scripts from the repository root, against this test's stack and env file."""
    result = subprocess.run(
        ["bash", str(SCRIPTS / name), *args],  # noqa: S607 - bash on the runner, fixed script
        cwd=ROOT,
        check=False,
        capture_output=True,
        text=True,
        timeout=UP_TIMEOUT_SECONDS,
        env={**os.environ, "COMPOSE_PROJECT_NAME": project, "SYNAPSE_ENV_FILE": str(env_file)},
    )
    if result.returncode != 0:
        raise AssertionError(f"{name} exited {result.returncode}:\n{result.stderr[-3000:]}")
    return result.stdout


def backup(project: str, env_file: Path, folder: Path) -> tuple[Path, Path]:
    """Take a backup; return its dump and its tombstone list."""
    out = run_script("backup.sh", str(folder), project=project, env_file=env_file)
    words = out.split()
    assert words[:2] == ["Backup", "written:"], out
    return Path(words[2]), Path(words[4])


def sql(project: str, env_file: Path, query: str, **variables: str) -> str:
    """One query against the stack's database; `:'name'` in the query takes a variable's value."""
    extra = [item for name, value in variables.items() for item in ("-v", f"{name}={value}")]
    result = compose(
        project,
        env_file,
        "exec",
        "-T",
        "postgres",
        "psql",
        "-U",
        "postgres",
        "-d",
        "synapse",
        "-At",
        *extra,
        "-c",
        query,
    )
    return result.stdout.strip()


def status_of(browser: Browser, method: str, path: str, payload: dict[str, str]) -> int:
    try:
        browser.json(method, path, payload)
    except urllib.error.HTTPError as error:
        return error.code
    return 200


def signed_up(email: str) -> Browser:
    """Sign an account up and in, the way `synapse smoke` does, keeping the browser's cookies."""
    browser = Browser()
    env = {"API_BASE_URL": API, "SMOKE_EMAIL": email, "SMOKE_PASSWORD": PASSWORD}
    smoke.run(env, opener=browser.opener.open)
    return browser


def test_restore_brings_data_back_and_deletes_again_accounts_deleted_since(
    tmp_path: Path,
) -> None:
    env_file = tmp_path / "env"
    write_env(env_file)
    project = f"synapse-backup-{uuid4().hex[:8]}"
    folder = tmp_path / "backups"
    try:
        compose(
            project,
            env_file,
            "up",
            "--build",
            "--detach",
            "--wait",
            "--wait-timeout",
            str(UP_TIMEOUT_SECONDS),
        )
        alice = signed_up(ALICE)
        bob = signed_up(BOB)

        # A backup from before the deletion: it still holds bob's account.
        dump_before, _ = backup(project, env_file, folder)

        bob.json("POST", "/v1/me/deletion", {"confirm": "delete"})
        deadline = time.monotonic() + TOMBSTONE_WAIT_SECONDS
        while sql(project, env_file, "SELECT count(*) FROM deletion_tombstones") == "0":
            assert time.monotonic() < deadline, "the deletion job did not finish"
            time.sleep(5)
        assert sql(project, env_file, USERS_BY_EMAIL, email=BOB) == "0"

        # The newest tombstone list is taken after the deletion, from the running stack.
        _, tombstones = backup(project, env_file, folder)
        assert tombstones.read_text(encoding="utf-8").strip() != ""

        run_script(
            "restore.sh", str(dump_before), str(tombstones), project=project, env_file=env_file
        )

        # Bob's account came back with the dump and was deleted again by the tombstone list.
        assert sql(project, env_file, USERS_BY_EMAIL, email=BOB) == "0"
        assert (
            status_of(bob, "POST", "/v1/auth/sign-in", {"email": BOB, "password": PASSWORD}) == 401
        )
        # The stack's only operator deletion is the one the restore made.
        assert (
            sql(
                project,
                env_file,
                "SELECT count(*) FROM audit_events "
                "WHERE event_type = 'account_deleted' AND actor_kind = 'operator'",
            )
            == "1"
        )

        # Alice's account is intact and signs in again.
        assert sql(project, env_file, USERS_BY_EMAIL, email=ALICE) == "1"
        alice.json("POST", "/v1/auth/sign-in", {"email": ALICE, "password": PASSWORD})
        assert alice.json("GET", "/v1/me")["email"] == ALICE

        with urllib.request.urlopen(f"{API}/readyz", timeout=10) as response:  # noqa: S310
            assert response.status == 200
    finally:
        save_stack_logs(project, env_file)
        compose(project, env_file, "down", "--volumes", "--remove-orphans", check=False)
