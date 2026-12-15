import traceback

import pytest
from fastapi.testclient import TestClient

from synapse.http.app import create_app
from synapse.platform.settings import InstanceFlags, SettingsError, load_settings
from tests.telemetry import LogCapture
from tests.unit.conftest import EMAIL_ENV

FLAGS = list(InstanceFlags.model_fields)
EMAIL_FOLLOWERS = {"require_email_confirmation", "reminders"}
# The agent layer is on in both modes unless its override turns it off.
ALWAYS_ON = {"agents"}


@pytest.fixture(autouse=True)
def email_settings(env: pytest.MonkeyPatch) -> None:
    # Hosted turns email on, which needs these; they change no flag.
    for name, value in EMAIL_ENV.items():
        env.setenv(name, value)


def flags(env: pytest.MonkeyPatch, mode: str, **overrides: str) -> dict[str, bool]:
    env.setenv("INSTANCE_MODE", mode)
    for name, value in overrides.items():
        env.setenv(f"FEATURE_{name.upper()}", value)
    return load_settings().flags().model_dump()


def default_of(mode: str, name: str) -> bool:
    return name in ALWAYS_ON or mode == "hosted"


def test_there_are_nine_flags() -> None:
    assert FLAGS == [
        "budgets",
        "agents",
        "demo",
        "byo_keys",
        "email",
        "require_email_confirmation",
        "reminders",
        "push",
        "billing",
    ]


def test_matrix_hosted_defaults_are_all_on(env: pytest.MonkeyPatch) -> None:
    assert flags(env, "hosted") == dict.fromkeys(FLAGS, True)


def test_self_host_defaults_are_all_off_but_agents(env: pytest.MonkeyPatch) -> None:
    assert flags(env, "self_host") == {name: name in ALWAYS_ON for name in FLAGS}


@pytest.mark.parametrize("mode", ["hosted", "self_host"])
@pytest.mark.parametrize("name", sorted(set(FLAGS) - EMAIL_FOLLOWERS - {"email"}))
def test_each_independent_flag_can_be_overridden(
    env: pytest.MonkeyPatch, mode: str, name: str
) -> None:
    expected = {flag: default_of(mode, flag) for flag in FLAGS}
    expected[name] = not expected[name]
    assert flags(env, mode, **{name: str(expected[name]).lower()}) == expected


def test_matrix_self_host_email_turns_on_its_followers(env: pytest.MonkeyPatch) -> None:
    on = {"email", *EMAIL_FOLLOWERS} | ALWAYS_ON
    assert flags(env, "self_host", email="true") == {name: name in on for name in FLAGS}


def test_hosted_without_email_turns_off_its_followers(env: pytest.MonkeyPatch) -> None:
    off = {"email", *EMAIL_FOLLOWERS}
    assert flags(env, "hosted", email="false") == {name: name not in off for name in FLAGS}


@pytest.mark.parametrize("name", sorted(EMAIL_FOLLOWERS))
def test_follower_can_be_turned_off_while_email_is_on(env: pytest.MonkeyPatch, name: str) -> None:
    result = flags(env, "hosted", **{name: "false"})
    assert result[name] is False
    assert result["email"] is True


@pytest.mark.parametrize("value", ["", "  "])
def test_blank_override_follows_the_mode(env: pytest.MonkeyPatch, value: str) -> None:
    assert flags(env, "hosted", billing=value)["billing"] is True


@pytest.mark.parametrize("mode", ["hosted", "self_host"])
@pytest.mark.parametrize("name", sorted(EMAIL_FOLLOWERS))
def test_matrix_follower_without_email_stops_startup(
    env: pytest.MonkeyPatch, mode: str, name: str
) -> None:
    env.setenv("INSTANCE_MODE", mode)
    env.setenv("FEATURE_EMAIL", "false")
    env.setenv(f"FEATURE_{name.upper()}", "true")
    with pytest.raises(SettingsError) as caught:
        load_settings()
    assert str(caught.value) == (
        f"Cannot start: invalid settings: FEATURE_{name.upper()} (needs FEATURE_EMAIL on). "
        "See .env.example."
    )


def test_matrix_bad_override_on_self_host_names_it(env: pytest.MonkeyPatch) -> None:
    env.setenv("FEATURE_REMINDERS", "true")  # self_host: email is off by default
    with pytest.raises(SettingsError, match="invalid settings: FEATURE_REMINDERS"):
        load_settings()


def test_invalid_email_flag_is_the_only_error(env: pytest.MonkeyPatch) -> None:
    env.setenv("FEATURE_EMAIL", "canary")
    env.setenv("FEATURE_REMINDERS", "true")
    with pytest.raises(SettingsError) as caught:
        load_settings()
    assert str(caught.value) == "Cannot start: invalid settings: FEATURE_EMAIL. See .env.example."


def test_non_boolean_override_is_invalid_without_its_value(env: pytest.MonkeyPatch) -> None:
    env.setenv("FEATURE_PUSH", "canary")
    with pytest.raises(SettingsError) as caught:
        load_settings()
    assert str(caught.value) == "Cannot start: invalid settings: FEATURE_PUSH. See .env.example."
    assert "canary" not in "".join(traceback.format_exception(caught.value))


def test_follower_check_waits_for_a_valid_mode(env: pytest.MonkeyPatch) -> None:
    env.setenv("INSTANCE_MODE", "canary")
    env.setenv("FEATURE_REMINDERS", "true")
    with pytest.raises(SettingsError) as caught:
        load_settings()
    assert str(caught.value) == "Cannot start: invalid settings: INSTANCE_MODE. See .env.example."


@pytest.mark.parametrize("mode", ["hosted", "self_host"])
def test_instance_endpoint_returns_the_flags(env: pytest.MonkeyPatch, mode: str) -> None:
    expected = flags(env, mode, push="true")
    with TestClient(create_app()) as client:
        response = client.get("/v1/instance")
    assert response.status_code == 200
    assert response.json() == {"mode": mode, "flags": expected, "oauth_providers": []}


def test_instance_request_is_logged_with_its_full_route(logs: LogCapture) -> None:
    with TestClient(create_app()) as client:
        client.get("/v1/instance")
    (line,) = logs.events("http_request")
    assert line["route"] == "/v1/instance"
