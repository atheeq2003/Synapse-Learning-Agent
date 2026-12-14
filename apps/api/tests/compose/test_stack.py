"""The compose stack, brought up for real: every health check passes, and a missing required value
stops the start and names it.

The live tests build the images and need a running Docker engine, so they run only when
SYNAPSE_COMPOSE_TEST=1 is set. The validation test needs only the Docker Compose CLI.

The live stack answers its LLM from the recorded replies (LLM_PROVIDER=fixture). The smoke test
signs up, streams a map and opens a thread through the one origin Caddy serves. CI runs the same
file twice: once plainly, and once with outbound traffic blocked (SYNAPSE_COMPOSE_BUILD=0 after
the images are built with SYNAPSE_COMPOSE_PREBUILD=1).
"""

import json
import os
import secrets
import shutil
import socket
import subprocess
import urllib.request
from collections.abc import Iterator
from http.cookiejar import CookieJar
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from synapse.cli import smoke
from synapse.http.session import CSRF_COOKIE, CSRF_HEADER

ROOT = Path(__file__).resolve().parents[4]
COMPOSE = ROOT / "infra" / "compose" / "docker-compose.yml"
DOCKER = shutil.which("docker") or "docker"
HAS_CLI = shutil.which("docker") is not None
LIVE = os.environ.get("SYNAPSE_COMPOSE_TEST") == "1" and HAS_CLI
# A full build with the embedding model takes a while on a cold cache.
UP_TIMEOUT_SECONDS = 1500


def free_ports(count: int) -> list[int]:
    """Distinct host ports nothing is bound to now, so the stack never collides with a service
    already on the runner (a fixed 443 was taken there once)."""
    probes = [socket.socket(socket.AF_INET, socket.SOCK_STREAM) for _ in range(count)]
    try:
        for probe in probes:
            probe.bind(("0.0.0.0", 0))  # noqa: S104 - a local probe, closed again at once
        return [probe.getsockname()[1] for probe in probes]
    finally:
        for probe in probes:
            probe.close()


# The host ports Caddy publishes for this test process: one stack runs at a time, so they are
# picked once. Through the one origin Caddy serves: the web app at `/`, the API at `/api`.
HTTP_PORT, HTTPS_PORT = free_ports(2)
ORIGIN = f"http://localhost:{HTTP_PORT}"
API = f"{ORIGIN}/api"
# Where the stack's last log lines are kept for CI to show after a failure (down removes the
# containers, so their logs are gone by then). Unset: nothing is kept.
LOG_DIR = os.environ.get("SYNAPSE_COMPOSE_LOG_DIR")
SMOKE_EMAIL = "smoke-canary@example.com"
SMOKE_PASSWORD = "compose-smoke-password-1"
MAP_STREAM_TIMEOUT_SECONDS = 300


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
        "WEB_BASE_URL": ORIGIN,
        "SITE_ADDRESS": "http://localhost",
        "HTTP_PORT": str(HTTP_PORT),
        "HTTPS_PORT": str(HTTPS_PORT),
        # The stack is served over plain http here, and a Secure cookie is never sent back over it.
        "COOKIE_SECURE": "false",
        "ANTHROPIC_API_KEY": "",
        "LLM_PROVIDER": "fixture",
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
            *args,
        ],
        check=False,
        capture_output=True,
        text=True,
        env=env,
        timeout=UP_TIMEOUT_SECONDS,
    )
    # On failure, show the engine's words: an exit status alone does not say which service broke.
    if check and result.returncode != 0:
        verb = args[0] if args else ""
        raise AssertionError(
            f"docker compose {verb} exited {result.returncode}:\n{result.stderr[-3000:]}"
        )
    return result


def save_stack_logs(project: str, env_file: Path) -> None:
    """Keep the stack's last log lines where CI can show them after a failed run."""
    if not LOG_DIR:
        return
    out = compose(
        project, env_file, "logs", "--no-color", "--timestamps", "--tail", "300", check=False
    )
    log_dir = Path(LOG_DIR)
    log_dir.mkdir(parents=True, exist_ok=True)
    (log_dir / "stack.log").write_text(out.stdout + out.stderr, encoding="utf-8")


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
        # The guarded CI job builds first (outbound traffic blocked, no building there).
        build = os.environ.get("SYNAPSE_COMPOSE_BUILD", "1") != "0"
        # --build is a flag of "up", so it goes after the verb.
        flags = ["--build"] if build else []
        compose(
            project,
            env_file,
            "up",
            *flags,
            "--detach",
            "--wait",
            "--wait-timeout",
            str(UP_TIMEOUT_SECONDS),
        )
        yield project, env_file
    finally:
        save_stack_logs(project, env_file)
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
    with urllib.request.urlopen(f"{API}/readyz", timeout=10) as response:  # noqa: S310
        assert response.status == 200
        body = json.loads(response.read())
    assert body["status"] == "ok"
    assert set(body["checks"]) == {"postgres", "redis", "schema", "embedding"}
    with urllib.request.urlopen(f"{ORIGIN}/", timeout=10) as response:  # noqa: S310
        assert response.status == 200


@pytest.mark.skipif(
    not LIVE or os.environ.get("SYNAPSE_COMPOSE_PREBUILD") != "1",
    reason="set SYNAPSE_COMPOSE_PREBUILD=1 with a running Docker engine",
)
def test_images_and_base_images_are_ready_before_outbound_is_blocked(tmp_path: Path) -> None:
    env_file = tmp_path / "env"
    write_env(env_file)
    compose("synapse-prebuild", env_file, "pull", "--ignore-buildable")
    compose("synapse-prebuild", env_file, "build")


class Browser:
    """A client that keeps cookies, as the web app does on its own origin."""

    def __init__(self) -> None:
        self.jar = CookieJar()
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.jar))

    def _csrf(self) -> str:
        # No cookie means signed out (deleting an account clears it): send an empty token.
        return next((c.value or "" for c in self.jar if c.name == CSRF_COOKIE), "")

    def json(self, method: str, path: str, payload: dict[str, Any] | None = None) -> Any:
        headers: dict[str, str] = {}
        data = None
        if payload is not None:
            data = json.dumps(payload).encode()
            headers["Content-Type"] = "application/json"
        if method != "GET":
            headers[CSRF_HEADER] = self._csrf()
        request = urllib.request.Request(  # noqa: S310 - the local origin only
            f"{API}{path}", data=data, method=method, headers=headers
        )
        with self.opener.open(request, timeout=60) as response:
            return json.loads(response.read())

    def events_until_done(self, path: str) -> list[tuple[str, dict[str, Any]]]:
        """Read server-sent events until the map ends (`map.done` or `map.failed`)."""
        request = urllib.request.Request(  # noqa: S310 - the local origin only
            f"{API}{path}", headers={"Accept": "text/event-stream"}
        )
        events: list[tuple[str, dict[str, Any]]] = []
        kind, data = "", ""
        with self.opener.open(request, timeout=MAP_STREAM_TIMEOUT_SECONDS) as response:
            for raw in response:
                line = raw.decode("utf-8").rstrip("\r\n")
                if line.startswith("event: "):
                    kind = line[len("event: ") :]
                elif line.startswith("data: "):
                    data = line[len("data: ") :]
                elif line == "" and kind:
                    events.append((kind, json.loads(data)))
                    kind, data = "", ""
                    if events[-1][0] in {"map.done", "map.failed"}:
                        break
        return events


@pytest.mark.skipif(not LIVE, reason="set SYNAPSE_COMPOSE_TEST=1 with a running Docker engine")
def test_signs_up_streams_a_map_from_fixtures_and_opens_a_thread(stack: tuple[str, Path]) -> None:
    browser = Browser()
    env = {
        "API_BASE_URL": API,
        "SMOKE_EMAIL": SMOKE_EMAIL,
        "SMOKE_PASSWORD": SMOKE_PASSWORD,
        "WEB_BASE_URL": ORIGIN,
    }
    # The same steps as `synapse smoke`: readiness, sign-up, sign-in, /v1/me, the CORS preflight.
    passed = smoke.run(env, opener=browser.opener.open)
    assert passed == ["readyz", "sign-up", "sign-in", "me", "cors"]

    topic = browser.json("POST", "/v1/topics", {"text": "gradient descent"})
    assert topic["status"] == "resolved"
    assert topic["map_status"] in {"started", "attached", "cached"}

    events = browser.events_until_done(f"/v1/topics/{topic['topic_id']}/map/stream")
    assert events[-1][0] == "map.done", [kind for kind, _ in events][-5:]
    names = {data["name"] for kind, data in events if kind == "map.node"}
    assert names == {
        "Gradient Descent",
        "Partial Derivative",
        "Loss Function",
        "Learning Rate",
        "Derivative",
        "Function",
    }
    done = events[-1][1]
    assert (done["nodes"], done["edges"], done["dropped_edges"]) == (6, 6, [])

    thread = browser.json("POST", f"/v1/concepts/{topic['concept_id']}/thread")
    assert thread["concept_id"] == topic["concept_id"]
    assert thread["messages"] == []
