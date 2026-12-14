"""Run the real architecture rules against deliberately bad code."""

import os
import shutil
import subprocess
import sysconfig
from pathlib import Path

import pytest

API = Path(__file__).resolve().parents[2]
REPO = API.parents[1]
MODULES = ["identity", "graph", "learning", "tutor", "memory", "budget", "audit", "agents"]


def run(tool: str, *args: str, cwd: Path) -> subprocess.CompletedProcess[str]:
    executable = shutil.which(tool, path=sysconfig.get_path("scripts"))
    assert executable is not None, f"{tool} is not installed"
    return subprocess.run(
        [executable, *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        env={**os.environ, "PYTHONPATH": str(cwd), "PYTHONUTF8": "1", "COLUMNS": "200"},
        check=False,
    )


@pytest.fixture
def project(tmp_path: Path) -> Path:
    ignore = shutil.ignore_patterns("__pycache__")
    shutil.copytree(API / "synapse", tmp_path / "synapse", ignore=ignore)
    for name in ("pyproject.toml", ".importlinter"):
        shutil.copy(API / name, tmp_path / name)
    return tmp_path


def write(project: Path, path: str, text: str) -> None:
    target = project / "synapse" / path
    target.parent.mkdir(parents=True, exist_ok=True)
    folder = target.parent
    while folder != project:
        (folder / "__init__.py").touch()
        folder = folder.parent
    target.write_text(text, encoding="utf-8")


def lint_imports(project: Path) -> subprocess.CompletedProcess[str]:
    return run("lint-imports", "--no-cache", cwd=project)


def test_clean_tree_keeps_every_contract(project: Path) -> None:
    result = lint_imports(project)
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize(
    ("path", "statement", "contract"),
    [
        ("graph/core/bad.py", "import synapse.platform.settings", "core packages are pure"),
        ("graph/core/bad.py", "import sqlalchemy", "core packages are pure"),
        ("graph/core/bad.py", "import redis", "core packages are pure"),
        ("graph/core/bad.py", "import httpx", "core packages are pure"),
        ("graph/core/bad.py", "import asyncpg", "core packages are pure"),
        ("graph/core/bad.py", "import random", "core packages are pure"),
        ("graph/core/bad.py", "import secrets", "core packages are pure"),
        ("graph/core/bad.py", "import fastapi", "core packages are pure"),
        ("graph/core/bad.py", "import starlette", "core packages are pure"),
        ("graph/core/bad.py", "import pydantic_settings", "core packages are pure"),
        ("graph/core/bad.py", "import celery", "core packages are pure"),
        ("graph/core/bad.py", "import uvicorn", "core packages are pure"),
        ("graph/core/bad.py", "import alembic", "core packages are pure"),
        ("tutor/bad.py", "import anthropic", "provider SDKs only in LLM adapters"),
        ("tutor/bad.py", "import openai", "provider SDKs only in LLM adapters"),
        ("platform/llm/gateway.py", "import anthropic", "provider SDKs only in LLM adapters"),
        ("tutor/bad.py", "import langfuse", "the Langfuse SDK only in the LLM recorder"),
        ("platform/llm/gateway.py", "import langfuse", "the Langfuse SDK only in the LLM recorder"),
        (
            "tutor/service.py",
            "from synapse.platform.llm.adapters.fixture import FixtureAdapter",
            "modules reach LLM adapters only through the gateway",
        ),
        ("tutor/bad.py", "import langgraph", "langgraph only in the relate planner"),
        ("tutor/bad.py", "import langchain", "no LangChain anywhere"),
        ("tutor/bad.py", "import langchain_core", "no LangChain anywhere"),
        ("tutor/bad.py", "import langchain_community", "no LangChain anywhere"),
        ("tutor/bad.py", "import langchain_anthropic", "no LangChain anywhere"),
        ("tutor/bad.py", "import langchain_openai", "no LangChain anywhere"),
        (
            "agents/bad.py",
            "from synapse.platform.llm.adapters.fixture import FixtureAdapter",
            "modules reach LLM adapters only through the gateway",
        ),
        (
            "agents/bad.py",
            "import synapse.graph.repository",
            "agents use other modules only through their service",
        ),
        (
            "agents/bad.py",
            "import synapse.memory.repository",
            "agents use other modules only through their service",
        ),
        (
            "tutor/bad.py",
            "import synapse.agents.config",
            "no module imports agents except http and the worker",
        ),
        (
            "cli/bad.py",
            "import synapse.agents.config",
            "no module imports agents except http and the worker",
        ),
        (
            "platform/bad.py",
            "import synapse.agents.config",
            "no module imports agents except http and the worker",
        ),
        (
            "byo_keys/bad.py",
            "import synapse.agents.config",
            "no module imports agents except http and the worker",
        ),
        (
            "tutor/bad.py",
            "from synapse.platform.llm.steps import ToolSpec",
            "only agents may use the tool-step vocabulary",
        ),
        (
            "graph/bad.py",
            "from synapse.platform.llm.steps import ToolCall",
            "only agents may use the tool-step vocabulary",
        ),
    ],
)
def test_bad_import_breaks_its_contract(
    project: Path, path: str, statement: str, contract: str
) -> None:
    write(project, path, statement + "\n")
    result = lint_imports(project)
    assert result.returncode != 0
    assert f"{contract} BROKEN" in " ".join(result.stdout.split())


@pytest.mark.parametrize(
    ("path", "statement"),
    [
        ("platform/llm/adapters/anthropic.py", "import anthropic"),
        ("platform/llm/langfuse.py", "import langfuse"),
        ("tutor/relate/graph.py", "import langgraph.graph"),
        ("agents/bad.py", "import synapse.learning.service"),
        ("agents/bad.py", "import synapse.platform.llm.gateway"),
        ("platform/llm/adapters/base.py", "from synapse.platform.llm.steps import ToolSpec"),
    ],
)
def test_allowed_import_is_accepted(project: Path, path: str, statement: str) -> None:
    write(project, path, statement + "\n")
    result = lint_imports(project)
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize(
    "code",
    [
        "from datetime import UTC, datetime\n\nNOW = datetime.now(UTC)\n",
        "from datetime import datetime\n\nTODAY = datetime.today()\n",
        "from datetime import datetime\n\nNOW = datetime.utcnow()\n",
        "from datetime import date\n\nTODAY = date.today()\n",
        "import time\n\nNOW = time.time()\n",
        "import uuid\n\nID = uuid.uuid1()\n",
        "import uuid\n\nID = uuid.uuid4()\n",
        "import os\n\nSEED = os.urandom(8)\n",
    ],
)
@pytest.mark.parametrize(("folder", "allowed"), [("graph/core", False), ("platform", True)])
def test_clock_calls_are_banned_only_in_core(
    project: Path, folder: str, allowed: bool, code: str
) -> None:
    write(project, f"{folder}/clock.py", code)
    result = run("ruff", "check", "--no-cache", f"synapse/{folder}/clock.py", cwd=project)
    assert ("TID251" not in result.stdout) is allowed, result.stdout + result.stderr
    assert (result.returncode == 0) is allowed


def test_source_tree_has_the_agreed_folders() -> None:
    for module in MODULES:
        assert (API / "synapse" / module / "core" / "__init__.py").is_file()
        assert (API / "synapse" / module / "service.py").is_file()
    for package in ("platform", "http", "cli", "prompts"):
        assert (API / "synapse" / package / "__init__.py").is_file()
    for folder in (
        "apps/api/migrations",
        "apps/web",
        "packages/api-client",
        "evals",
        "config",
        "infra/compose",
        "infra/grafana/dashboards",
        "docs",
    ):
        assert (REPO / folder).is_dir(), folder
