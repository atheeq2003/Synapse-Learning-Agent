import re
import traceback
from pathlib import Path

import pytest
from fastapi import FastAPI

from synapse import __main__ as entry
from synapse.http.app import create_app
from synapse.platform.settings import Settings, SettingsError, load_settings

REPO = Path(__file__).resolve().parents[4]


def test_app_is_created_with_valid_settings(env: pytest.MonkeyPatch) -> None:
    app = create_app()
    assert isinstance(app, FastAPI)
    assert app.state.settings.instance_mode == "self_host"


@pytest.mark.parametrize("name", ["INSTANCE_MODE", "DATABASE_URL", "REDIS_URL"])
def test_missing_setting_is_named(env: pytest.MonkeyPatch, name: str) -> None:
    env.delenv(name)
    with pytest.raises(SettingsError) as caught:
        create_app()
    assert str(caught.value) == (
        f"Cannot start: missing required settings: {name}. See .env.example."
    )


def test_all_missing_settings_are_in_one_message(env: pytest.MonkeyPatch) -> None:
    env.delenv("DATABASE_URL")
    env.delenv("REDIS_URL")
    with pytest.raises(SettingsError, match="DATABASE_URL, REDIS_URL"):
        load_settings()


@pytest.mark.parametrize("blank", ["", "   "])
@pytest.mark.parametrize("name", ["INSTANCE_MODE", "DATABASE_URL", "REDIS_URL"])
def test_blank_counts_as_missing(env: pytest.MonkeyPatch, name: str, blank: str) -> None:
    env.setenv(name, blank)
    with pytest.raises(SettingsError, match=f"missing required settings: {name}"):
        load_settings()


def test_invalid_value_is_named_and_never_shown(env: pytest.MonkeyPatch) -> None:
    env.setenv("INSTANCE_MODE", "cloud-canary")
    with pytest.raises(SettingsError, match="invalid settings: INSTANCE_MODE") as caught:
        load_settings()
    assert "canary" not in "".join(traceback.format_exception(caught.value))


def test_entry_point_prints_one_line_and_fails(
    env: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    env.delenv("DATABASE_URL")
    assert entry.main() == 1
    lines = capsys.readouterr().err.splitlines()
    assert len(lines) == 1
    assert "DATABASE_URL" in lines[0]


def test_entry_point_serves_the_app(env: pytest.MonkeyPatch) -> None:
    served: list[tuple[object, dict[str, object]]] = []
    env.setattr("uvicorn.run", lambda app, **options: served.append((app, options)))
    assert entry.main() == 0
    app, options = served[0]
    assert isinstance(app, FastAPI)
    assert options == {"host": "127.0.0.1", "port": 8000}


def test_env_example_lists_every_setting_with_a_comment() -> None:
    lines = (REPO / ".env.example").read_text(encoding="utf-8").splitlines()
    names = set()
    for previous, line in zip(["", *lines], lines, strict=False):
        if match := re.match(r"([A-Z0-9_]+)=", line):
            names.add(match[1])
            assert previous.startswith("#"), f"{match[1]} has no comment"
    assert names == {name.upper() for name in Settings.model_fields}
