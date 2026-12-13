"""Upgrade of a compose stack in place: data written by the previous release's API image is still
there, and answers, after the current images start with no manual step.

The previous image is named by SYNAPSE_UPGRADE_PREVIOUS_IMAGE and must already be present on the
host (CI pulls it first). It runs with the current compose file; its migrate step runs only
`alembic upgrade head` after the roles are set up, since the current migrate command is newer than
some earlier images. Needs a running Docker engine: SYNAPSE_COMPOSE_TEST=1.
"""

import os
import subprocess
from pathlib import Path
from uuid import uuid4

import pytest

from synapse.cli import smoke
from tests.compose.test_stack import (
    API,
    COMPOSE,
    DOCKER,
    LIVE,
    UP_TIMEOUT_SECONDS,
    Browser,
    compose,
    containers,
    save_stack_logs,
    write_env,
)

PREVIOUS_IMAGE = os.environ.get("SYNAPSE_UPGRADE_PREVIOUS_IMAGE", "")
EMAIL = "upgrade-canary@example.com"
PASSWORD = "upgrade-canary-password-1"
# The previous release's migrate step: roles, then the schema (no newer config check).
PREVIOUS_MIGRATE = "synapse roles bootstrap && alembic upgrade head"

pytestmark = [
    pytest.mark.skipif(not LIVE, reason="set SYNAPSE_COMPOSE_TEST=1 with a running Docker engine"),
    pytest.mark.skipif(
        not PREVIOUS_IMAGE, reason="set SYNAPSE_UPGRADE_PREVIOUS_IMAGE to the previous API image"
    ),
]


def run(
    project: str,
    env_file: Path,
    *args: str,
    files: tuple[Path, ...] = (),
    api_image: str = "",
) -> subprocess.CompletedProcess[str]:
    """`docker compose` with extra compose files and the API image set for this call only."""
    keys = {line.split("=", 1)[0] for line in env_file.read_text(encoding="utf-8").splitlines()}
    inherited = {k: v for k, v in os.environ.items() if k not in keys}
    env = {**inherited, "SYNAPSE_ENV_FILE": str(env_file), "SYNAPSE_API_IMAGE": api_image}
    extra = [item for path in files for item in ("-f", str(path))]
    result = subprocess.run(
        [
            DOCKER,
            "compose",
            "--project-name",
            project,
            "--env-file",
            str(env_file),
            "-f",
            str(COMPOSE),
            *extra,
            *args,
        ],
        check=False,
        capture_output=True,
        text=True,
        env=env,
        timeout=UP_TIMEOUT_SECONDS,
    )
    if result.returncode != 0:
        raise AssertionError(
            f"docker compose {' '.join(args[:1])} exited {result.returncode}:\n"
            f"{result.stderr[-3000:]}"
        )
    return result


def test_previous_release_upgrades_with_no_manual_steps_and_the_data_survives(
    tmp_path: Path,
) -> None:
    env_file = tmp_path / "env"
    write_env(env_file)
    previous_migrate = tmp_path / "previous-migrate.yml"
    previous_migrate.write_text(
        "services:\n  migrate:\n    command:\n      - sh\n      - -c\n"
        f"      - '{PREVIOUS_MIGRATE}'\n",
        encoding="utf-8",
    )
    project = f"synapse-upgrade-{uuid4().hex[:8]}"
    try:
        # The old release first, on the same stack definition, with its own API image.
        compose(project, env_file, "build", "web")
        run(
            project,
            env_file,
            "up",
            "--detach",
            "--no-build",
            "--wait",
            "--wait-timeout",
            str(UP_TIMEOUT_SECONDS),
            files=(previous_migrate,),
            api_image=PREVIOUS_IMAGE,
        )
        browser = Browser()
        smoke_env = {"API_BASE_URL": API, "SMOKE_EMAIL": EMAIL, "SMOKE_PASSWORD": PASSWORD}
        smoke.run(smoke_env, opener=browser.opener.open)

        # The current release, built from this checkout, started over the same volumes.
        compose(project, env_file, "build", "api")
        run(
            project,
            env_file,
            "up",
            "--detach",
            "--wait",
            "--wait-timeout",
            str(UP_TIMEOUT_SECONDS),
        )

        assert containers(project, env_file)["migrate"]["ExitCode"] == 0
        browser.json("POST", "/v1/auth/sign-in", {"email": EMAIL, "password": PASSWORD})
        assert browser.json("GET", "/v1/me")["email"] == EMAIL
    finally:
        save_stack_logs(project, env_file)
        compose(project, env_file, "down", "--volumes", "--remove-orphans", check=False)
