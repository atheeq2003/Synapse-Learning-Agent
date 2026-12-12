"""The compose stack, brought up for real: every health check passes, and a missing required value
stops the start and names it.

The live test builds the images and needs a running Docker engine, so it runs only when
SYNAPSE_COMPOSE_TEST=1 is set. The validation test needs only the Docker Compose CLI.
"""

import json
import os
import secrets
import shutil
import subprocess
import urllib.request
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

ROOT = Path(__file__).resolve().parents[4]
COMPOSE = ROOT / "infra" / "compose" / "docker-compose.yml"
DOCKER = shutil.which("docker") or "docker"
HAS_CLI = shutil.which("docker") is not None
LIVE = os.environ.get("SYNAPSE_COMPOSE_TEST") == "1" and HAS_CLI
# A full build with the embedding model takes a while on a cold cache.
UP_TIMEOUT_SECONDS = 1500


def hex_secret() -> str:
    return secrets.token_hex(32)


def write_env(path: Path, *, drop: str | None = None) -> None:
    """A complete env file with fake values, pointing at the compose network's host names."""
    pg = secrets.token_hex(16)
    values = {
        "INSTANCE_MODE": "self_host",
        "POSTGRES_PASSWORD": pg,
        "ADMIN_DATABASE_URL": f"postgresql+asyncpg://postgres:{pg}@postgres:5432/synapse",
        "DATABASE_URL": f"postgresql+asyncpg://synapse_app:{pg}-app@postgres:5432/synapse",
        "MIGRATE_DATABASE_URL": f"postgresql+asyncpg://synapse_migrate:{pg}-migrate@postgres:5432/synapse",
        "CONTENT_DATABASE_URL": f"postgresql+asyncpg://synapse_content:{pg}-content@postgres:5432/synapse",
        "SCHED_DATABASE_URL": f"postgresql+asyncpg://synapse_sched:{pg}-sched@postgres:5432/synapse",
        "MAINT_DATABASE_URL": f"postgresql+asyncpg://synapse_maint:{pg}-maint@postgres:5432/synapse",
        "REDIS_URL": "redis://redis:6379/0",
        "USER_REF_SECRET": hex_secret(),
        "EXPORT_LINK_SECRET": hex_secret(),
        "WEB_BASE_URL": "http://localhost",
        "SITE_ADDRESS": "http://localhost",
        "ANTHROPIC_API_KEY": "",
    }
    if drop is not None:
        values.pop(drop)
    path.write_text("".join(f"{k}={v}\n" for k, v in values.items()), encoding="utf-8")


def compose(
    project: str, env_file: Path, *args: str, check: bool = True
) -> subprocess.CompletedProcess[str]:
    # A variable exported in the shell overrides the env file, so drop the ones the file sets.
    keys = {line.split("=", 1)[0] for line in env_file.read_text(encoding="utf-8").splitlines()}
    inherited = {k: v for k, v in os.environ.items() if k not in keys}
    env = {**inherited, "SYNAPSE_ENV_FILE": str(env_file)}
    return subprocess.run(
        [
            DOCKER,
            "compose",
            "--project-name",
            project,
            "--env-file",
            str(env_file),
            "-f",
            str(COMPOSE),
            *args,
        ],
        check=check,
        capture_output=True,
        text=True,
        env=env,
        timeout=UP_TIMEOUT_SECONDS,
    )


def containers(project: str, env_file: Path) -> dict[str, dict[str, Any]]:
    out = compose(project, env_file, "ps", "--all", "--format", "json").stdout.strip()
    items = (
        json.loads(out) if out.startswith("[") else [json.loads(line) for line in out.splitlines()]
    )
    return {item["Service"]: item for item in items}


@pytest.mark.skipif(not HAS_CLI, reason="needs the docker CLI")
def test_missing_required_value_stops_with_its_name(tmp_path: Path) -> None:
    env_file = tmp_path / "env"
    write_env(env_file, drop="WEB_BASE_URL")
    result = compose("synapse-validate", env_file, "config", "--quiet", check=False)
    assert result.returncode != 0
    assert "WEB_BASE_URL" in result.stderr


@pytest.fixture(scope="module")
def stack(tmp_path_factory: pytest.TempPathFactory) -> Iterator[tuple[str, Path]]:
    if not LIVE:
        pytest.skip("set SYNAPSE_COMPOSE_TEST=1 with a running Docker engine")
    work = tmp_path_factory.mktemp("compose")
    env_file = work / "env"
    write_env(env_file)
    project = f"synapse-test-{uuid4().hex[:8]}"
    try:
        compose(
            project,
            env_file,
            "up",
            "--detach",
            "--build",
            "--wait",
            "--wait-timeout",
            str(UP_TIMEOUT_SECONDS),
        )
        yield project, env_file
    finally:
        compose(project, env_file, "down", "--volumes", "--remove-orphans", check=False)


@pytest.mark.parametrize("service", ["postgres", "redis", "api", "worker", "web"])
def test_health_check_passes(stack: tuple[str, Path], service: str) -> None:
    project, env_file = stack
    assert containers(project, env_file)[service]["Health"] == "healthy"


def test_migrate_ran_once_and_succeeded(stack: tuple[str, Path]) -> None:
    project, env_file = stack
    migrate = containers(project, env_file)["migrate"]
    assert migrate["State"] == "exited"
    assert migrate["ExitCode"] == 0


@pytest.mark.parametrize("service", ["beat", "caddy"])
def test_service_is_running(stack: tuple[str, Path], service: str) -> None:
    project, env_file = stack
    assert containers(project, env_file)[service]["State"] == "running"


def test_one_origin_serves_the_app_and_the_api(stack: tuple[str, Path]) -> None:
    with urllib.request.urlopen("http://localhost/api/readyz", timeout=10) as response:
        assert response.status == 200
        body = json.loads(response.read())
    assert body["status"] == "ok"
    assert set(body["checks"]) == {"postgres", "redis", "schema", "embedding"}
    with urllib.request.urlopen("http://localhost/", timeout=10) as response:
        assert response.status == 200
