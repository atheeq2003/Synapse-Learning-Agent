"""The compose stack's shape, checked without Docker: start order, health checks, published ports,
profiles, and that every variable the file reads is documented in `.env.example`."""

import re
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[4]
COMPOSE = ROOT / "infra" / "compose" / "docker-compose.yml"
CADDYFILE = ROOT / "infra" / "compose" / "Caddyfile"
WEB_DOCKERFILE = ROOT / "apps" / "web" / "Dockerfile"
ENV_EXAMPLE = ROOT / ".env.example"
# A test seam for the file path (see the x-env-file anchor), not an operator setting.
NOT_DOCUMENTED = {"SYNAPSE_ENV_FILE"}
DEFAULT_SERVICES = {"postgres", "redis", "migrate", "api", "worker", "beat", "web", "caddy"}


@pytest.fixture(scope="module")
def stack() -> dict[str, Any]:
    document: dict[str, Any] = yaml.safe_load(COMPOSE.read_text(encoding="utf-8"))
    return document


def services(stack: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return stack["services"]  # type: ignore[no-any-return]


def default_services(stack: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {name: svc for name, svc in services(stack).items() if "profiles" not in svc}


def test_default_profile_has_the_stack_services(stack: dict[str, Any]) -> None:
    assert set(default_services(stack)) == DEFAULT_SERVICES


def test_optional_profiles_hold_their_services(stack: dict[str, Any]) -> None:
    profiled = {
        name: set(svc["profiles"]) for name, svc in services(stack).items() if "profiles" in svc
    }
    assert {name for name, p in profiled.items() if p == {"observability"}} == {"otel-lgtm"}
    langfuse = {name for name, p in profiled.items() if p == {"langfuse"}}
    assert langfuse == {
        "langfuse-db",
        "langfuse-clickhouse",
        "langfuse-minio",
        "langfuse-web",
        "langfuse-worker",
    }


def test_migrate_runs_settings_check_then_roles_then_schema(stack: dict[str, Any]) -> None:
    command = " ".join(services(stack)["migrate"]["command"])
    first = command.index("synapse config check")
    second = command.index("synapse roles bootstrap")
    third = command.index("alembic upgrade head")
    assert first < second < third


@pytest.mark.parametrize("name", ["api", "worker", "beat"])
def test_app_services_wait_for_migrate_to_finish(stack: dict[str, Any], name: str) -> None:
    depends = services(stack)[name]["depends_on"]
    assert depends["migrate"]["condition"] == "service_completed_successfully"


def test_worker_waits_for_postgres_too(stack: dict[str, Any]) -> None:
    depends = services(stack)["worker"]["depends_on"]
    assert depends["postgres"]["condition"] == "service_healthy"


def test_exactly_one_beat(stack: dict[str, Any]) -> None:
    beat = services(stack)["beat"]
    assert "replicas" not in beat.get("deploy", {})
    assert "scale" not in beat
    assert "beat" in beat["command"]
    worker = services(stack)["worker"]
    assert "worker" in worker["command"]
    assert worker["command"][worker["command"].index("-Q") + 1] == "map,default,agent"


def test_api_health_is_readyz_and_worker_health_is_celery_ping(stack: dict[str, Any]) -> None:
    api_test = " ".join(services(stack)["api"]["healthcheck"]["test"])
    worker_test = " ".join(services(stack)["worker"]["healthcheck"]["test"])
    assert "/readyz" in api_test
    assert "inspect ping" in worker_test


def test_data_services_publish_no_ports(stack: dict[str, Any]) -> None:
    for name in ("postgres", "redis", "api", "worker", "beat", "migrate", "web"):
        assert "ports" not in services(stack)[name], name


def test_only_caddy_publishes_to_the_network(stack: dict[str, Any]) -> None:
    published = {
        name: svc["ports"] for name, svc in default_services(stack).items() if svc.get("ports")
    }
    assert published == {"caddy": ["${HTTP_PORT:-80}:80", "${HTTPS_PORT:-443}:443"]}


def test_optional_ports_stay_on_localhost(stack: dict[str, Any]) -> None:
    for name, svc in services(stack).items():
        for port in svc.get("ports", []):
            if "profiles" in svc:
                assert port.startswith("127.0.0.1:"), (name, port)


def test_runtime_services_never_get_the_superuser_url(stack: dict[str, Any]) -> None:
    for name in ("api", "worker", "beat"):
        assert services(stack)[name]["environment"]["ADMIN_DATABASE_URL"] == ""
        assert services(stack)[name]["environment"]["POSTGRES_PASSWORD"] == ""
    assert "ADMIN_DATABASE_URL" not in (services(stack)["migrate"].get("environment") or {})


def test_only_migrate_reads_the_whole_env_file(stack: dict[str, Any]) -> None:
    # The env file holds every secret. Services that need only a few values name them instead.
    for name in ("postgres", "redis", "web", "caddy"):
        assert "env_file" not in services(stack)[name], name
    assert services(stack)["caddy"]["environment"]["SITE_ADDRESS"] == "${SITE_ADDRESS:-localhost}"


def test_fixed_settings_hold_for_the_container_layout(stack: dict[str, Any]) -> None:
    for name in ("api", "worker", "beat"):
        env = services(stack)[name]["environment"]
        assert env["TRUSTED_PROXY_HOPS"] == "1"
        assert env["EMBEDDING_CACHE_DIR"] == "/opt/models"
        assert env["EXPORT_LOCAL_DIR"] == "/var/lib/synapse/exports"


def test_web_build_takes_the_api_address_from_the_web_origin(stack: dict[str, Any]) -> None:
    args = services(stack)["web"]["build"]["args"]
    assert (
        args["NEXT_PUBLIC_API_BASE_URL"]
        == "${WEB_BASE_URL:?set WEB_BASE_URL in .env (the public address, no trailing slash)}/api"
    )


def test_caddy_serves_the_web_app_at_root_and_the_api_at_api() -> None:
    text = CADDYFILE.read_text(encoding="utf-8")
    assert "handle_path /api/*" in text
    assert "reverse_proxy api:8000" in text
    assert "reverse_proxy web:3000" in text


def test_every_variable_the_file_reads_is_in_env_example() -> None:
    read = set(re.findall(r"\$\{([A-Z][A-Z0-9_]*)", COMPOSE.read_text(encoding="utf-8")))
    documented = set(
        re.findall(r"^([A-Z][A-Z0-9_]*)=", ENV_EXAMPLE.read_text(encoding="utf-8"), re.MULTILINE)
    )
    assert read - NOT_DOCUMENTED <= documented, sorted(read - documented)


def test_next_telemetry_is_off_in_every_web_image_stage() -> None:
    # The first chunk is the comment header; each stage after it starts with its FROM line.
    stages = WEB_DOCKERFILE.read_text(encoding="utf-8").split("\nFROM ")[1:]
    assert len(stages) == 2
    for stage in stages:
        assert "NEXT_TELEMETRY_DISABLED=1" in stage, stage.splitlines()[0]
