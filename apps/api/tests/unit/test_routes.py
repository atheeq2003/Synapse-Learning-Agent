"""Rules every route follows: under /v1, effects declared, errors mapped, client up to date."""

import importlib
import pkgutil
import re
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI, Request
from fastapi.dependencies.models import Dependant
from fastapi.routing import APIRoute, RouteContext, iter_route_contexts
from fastapi.testclient import TestClient

import synapse
from synapse.cli.main import main, openapi_document
from synapse.errors import DomainError
from synapse.http.app import build_app, create_app
from synapse.http.effects import ALL_EFFECTS, EFFECTS_KEY, effects
from synapse.http.problems import STATUS_BY_CODE
from synapse.http.session import (
    CSRF_HEADER,
    SESSION_COOKIE,
    UNSAFE_METHODS,
    current_session,
    current_session_for_exit,
)

REPO = Path(__file__).resolve().parents[4]
CLIENT_SCHEMA = REPO / "packages" / "api-client" / "openapi.json"
ROOT_PATHS = {"/livez", "/readyz"}


def routes(app: FastAPI) -> list[RouteContext]:
    """Every served route, with included routers flattened and prefixes applied."""
    return list(iter_route_contexts(app.routes))


def effect_problems(app: FastAPI) -> list[str]:
    """Routes with missing or invalid effects; FastAPI's own docs routes are exempt."""
    docs = {path for path in (app.openapi_url, app.docs_url) if path}
    problems = []
    for route in routes(app):
        if not isinstance(route.original_route, APIRoute):
            if route.path not in docs:
                problems.append(f"{route.path} is not an APIRoute")
            continue
        declared = (route.original_route.openapi_extra or {}).get(EFFECTS_KEY)
        if not isinstance(declared, list) or not declared or not set(declared) <= ALL_EFFECTS:
            problems.append(f"{route.path} {sorted(route.methods or ())}: effects {declared!r}")
    return problems


def test_every_route_declares_valid_effects() -> None:
    app = build_app()
    assert effect_problems(app) == []


def test_routes_without_valid_effects_are_found() -> None:
    app = build_app()

    @app.get("/v1/none")
    async def none() -> None: ...

    @app.get("/v1/bad", openapi_extra={EFFECTS_KEY: ["delete"]})
    async def bad() -> None: ...

    @app.get("/v1/empty", openapi_extra={EFFECTS_KEY: []})
    async def empty() -> None: ...

    app.mount("/v1/mounted", FastAPI())
    found = effect_problems(app)
    assert len(found) == 4
    assert [line.split()[0] for line in found[:3]] == ["/v1/none", "/v1/bad", "/v1/empty"]


def test_effects_are_visible_at_runtime_and_in_the_schema() -> None:
    app = build_app()
    (instance,) = [route for route in routes(app) if route.path == "/v1/instance"]
    assert isinstance(instance.original_route, APIRoute)
    assert instance.original_route.openapi_extra == {EFFECTS_KEY: ["read"]}
    assert app.openapi()["paths"]["/v1/instance"]["get"][EFFECTS_KEY] == ["read"]


@pytest.mark.usefixtures("env")
def test_effects_are_readable_from_the_request() -> None:
    # What the demo guard will read; routes from included routers keep theirs too.
    app = create_app()
    seen: list[object] = []

    @app.middleware("http")
    async def record(request: Request, call_next: Any) -> Any:
        response = await call_next(request)
        seen.append(request.scope["route"].openapi_extra[EFFECTS_KEY])
        return response

    with TestClient(app) as client:
        assert client.get("/v1/instance").status_code == 200
    assert seen == [["read"]]


def test_effects_helper_sorts_and_rejects_bad_input() -> None:
    assert effects("write", "llm", "write") == {EFFECTS_KEY: ["llm", "write"]}
    with pytest.raises(ValueError, match="at least one"):
        effects()
    with pytest.raises(ValueError, match="Unknown effects: delete"):
        effects("delete")  # type: ignore[arg-type]


def test_every_schema_route_is_under_v1() -> None:
    app = build_app()
    paths = app.openapi()["paths"]
    assert paths
    assert [path for path in paths if not path.startswith("/v1/")] == []
    assert not ROOT_PATHS & set(paths)
    served = {route.path for route in routes(app)}
    assert served >= ROOT_PATHS  # health stays at the root, out of the schema


def test_docs_are_under_v1_and_redoc_is_off() -> None:
    app = build_app()
    assert (app.openapi_url, app.docs_url, app.redoc_url) == ("/v1/openapi.json", "/v1/docs", None)


def test_error_responses_are_documented_as_problems() -> None:
    schema = build_app().openapi()
    for operations in schema["paths"].values():
        for operation in operations.values():
            responses = operation["responses"]
            assert "422" not in responses  # FastAPI's own validation schema is not used
            content = responses["default"]["content"]
            assert content == {
                "application/problem+json": {"schema": {"$ref": "#/components/schemas/Problem"}}
            }
    assert "HTTPValidationError" not in schema["components"]["schemas"]


def session_routes(app: FastAPI) -> list[tuple[str, set[str], list[Dependant]]]:
    """(path, methods, current_session dependencies) for every route that needs a session."""
    found = []
    for route in routes(app):
        if not isinstance(route.original_route, APIRoute):
            continue
        uses = [
            dependency
            for dependency in route.original_route.dependant.dependencies
            if dependency.call in (current_session, current_session_for_exit)
        ]
        if uses:
            found.append((str(route.path), set(route.original_route.methods or ()), uses))
    return found


def test_session_routes_are_the_expected_ones() -> None:
    paths = {path for path, _, _ in session_routes(build_app())}
    assert paths >= {"/v1/me", "/v1/auth/sign-out"}


def test_session_dependency_ends_before_the_response() -> None:
    # Function scope: the route's transaction commits (or its error is answered) before the
    # client gets a success; request scope would commit after the response went out.
    for path, _, uses in session_routes(build_app()):
        assert [dependency.scope for dependency in uses] == ["function"], path


def test_session_routes_document_the_cookie_and_the_csrf_header() -> None:
    app = build_app()
    schema = app.openapi()
    scheme = schema["components"]["securitySchemes"]["session"]
    assert scheme == {
        "type": "apiKey",
        "in": "cookie",
        "name": SESSION_COOKIE,
        "description": scheme["description"],
    }
    for path, methods, _ in session_routes(app):
        for method in methods:
            operation = schema["paths"][path][method.lower()]
            assert operation["security"] == [{"session": []}], path
            headers = [p for p in operation.get("parameters", []) if p["in"] == "header"]
            if method in UNSAFE_METHODS:
                assert [(p["name"], p["required"]) for p in headers] == [(CSRF_HEADER, True)], path
            else:
                # Only the stream's resume header may appear on a safe route.
                assert [p["name"] for p in headers] in ([], ["Last-Event-ID"]), path


def test_pre_auth_routes_have_no_security() -> None:
    schema = build_app().openapi()
    for path in ("/v1/auth/sign-in", "/v1/auth/sign-up", "/v1/instance"):
        for operation in schema["paths"][path].values():
            assert "security" not in operation, path


def domain_errors() -> list[type[DomainError]]:
    for module in pkgutil.walk_packages(synapse.__path__, "synapse."):
        importlib.import_module(module.name)
    found: list[type[DomainError]] = []
    pending = list(DomainError.__subclasses__())
    while pending:
        error = pending.pop()
        pending.extend(error.__subclasses__())
        if error.__module__.startswith("synapse."):  # test doubles may be unmapped on purpose
            found.append(error)
    return found


def test_every_domain_error_code_has_a_status() -> None:
    errors = domain_errors()
    assert errors
    assert [error.__name__ for error in errors if error.code not in STATUS_BY_CODE] == []


def test_domain_error_codes_are_unique_snake_case() -> None:
    codes = [error.code for error in domain_errors()]
    assert len(codes) == len(set(codes))
    assert all(re.fullmatch(r"[a-z][a-z0-9]*(_[a-z0-9]+)*", code) for code in codes)


def test_committed_client_schema_matches_the_app() -> None:
    assert CLIENT_SCHEMA.read_text(encoding="utf-8") == openapi_document(), (
        "packages/api-client is stale: run `uv run synapse openapi --output "
        "../../packages/api-client/openapi.json` and `npm run generate -w @synapse/api-client`"
    )


def test_openapi_command_writes_stable_text(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    output = tmp_path / "openapi.json"
    assert main(["openapi", "--output", str(output)]) == 0
    assert output.read_bytes() == openapi_document().encode()
    assert output.read_bytes().endswith(b"}\n")
    assert b"\r\n" not in output.read_bytes()
    assert main(["openapi"]) == 0
    assert capsys.readouterr().out == openapi_document()


def test_openapi_command_needs_no_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("INSTANCE_MODE", "DATABASE_URL", "REDIS_URL", "USER_REF_SECRET"):
        monkeypatch.delenv(name, raising=False)
    assert '"/v1/instance"' in openapi_document()
