"""The operator commands' argument rules, the audit event coverage check, and the nightly audit
retention job's schedule and retention period."""

import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from celery.schedules import crontab

from synapse.audit.core import retention
from synapse.audit.core.events import EventType
from synapse.cli.main import _parser, main
from synapse.platform.jobs import AUDIT_PURGE_SCHEDULE, AUDIT_PURGE_TASK, build_celery
from synapse.platform.settings import Settings

SOURCE = Path(__file__).resolve().parents[2] / "synapse"

# Events the enum names that no code path records yet. Remove an entry when its path is added;
# the test fails if one is listed that is now recorded, so the list cannot go stale.
NOT_YET_RECORDED = {"EMAIL_CHANGED"}  # no email-change path exists yet


def recorded_event_names() -> set[str]:
    names: set[str] = set()
    for path in SOURCE.rglob("*.py"):
        if (
            path.name == "events.py"
            and path.parent.name == "core"
            and path.parent.parent.name == "audit"
        ):
            continue
        names |= set(re.findall(r"EventType\.([A-Z_]+)", path.read_text(encoding="utf-8")))
    return names


def test_every_event_type_in_the_enum_is_recorded_somewhere() -> None:
    enum_names = {event.name for event in EventType}

    missing = enum_names - recorded_event_names() - NOT_YET_RECORDED

    assert missing == set()


def test_the_not_yet_recorded_list_names_only_real_events_that_are_still_missing() -> None:
    enum_names = {event.name for event in EventType}

    assert enum_names >= NOT_YET_RECORDED
    assert NOT_YET_RECORDED.isdisjoint(recorded_event_names())


def test_operator_events_are_in_the_enum() -> None:
    for name in (
        "ROLES_BOOTSTRAPPED",
        "BASEMAP_REBUILT",
        "CONCEPTS_MERGED",
        "EMBEDDINGS_REEMBEDDED",
        "RESCORE_RUN",
    ):
        assert name in EventType.__members__


@pytest.mark.parametrize(
    "argv",
    [
        ["basemap", "rebuild"],
        ["basemap", "rebuild", "--topic", "not-an-id"],
        ["concepts", "merge", str(uuid4())],
        ["concepts", "merge", str(uuid4()), "not-an-id"],
        ["embeddings"],
    ],
)
def test_new_commands_reject_missing_or_malformed_arguments(argv: list[str]) -> None:
    with pytest.raises(SystemExit):
        _parser().parse_args(argv)


def test_new_commands_parse_their_arguments() -> None:
    topic, old, new = uuid4(), uuid4(), uuid4()

    rebuild = _parser().parse_args(["basemap", "rebuild", "--topic", str(topic)])
    merge = _parser().parse_args(["concepts", "merge", str(old), str(new)])
    reembed = _parser().parse_args(["embeddings", "reembed"])

    assert (rebuild.group, rebuild.action, rebuild.topic) == ("basemap", "rebuild", topic)
    assert (merge.group, merge.action, merge.old, merge.new) == ("concepts", "merge", old, new)
    assert (reembed.group, reembed.action) == ("embeddings", "reembed")


def test_merging_a_concept_into_itself_is_refused_before_any_database_is_touched(
    capsys: pytest.CaptureFixture[str],
) -> None:
    same = str(uuid4())

    assert main(["concepts", "merge", same, same]) == 1

    assert "cannot be merged into itself" in capsys.readouterr().err


def test_retention_is_one_year_before_now() -> None:
    now = datetime(2026, 12, 13, 12, 0, tzinfo=UTC)

    assert timedelta(days=365) == retention.RETENTION
    assert retention.cutoff(now) == datetime(2025, 12, 13, 12, 0, tzinfo=UTC)


def test_the_retention_job_runs_nightly_under_its_task_name(settings: Settings) -> None:
    schedule = build_celery(settings).conf.beat_schedule["purge-audit"]

    assert schedule["task"] == AUDIT_PURGE_TASK
    assert schedule["schedule"] == AUDIT_PURGE_SCHEDULE
    assert crontab(hour=3, minute=40) == AUDIT_PURGE_SCHEDULE


def test_the_retention_task_is_registered_in_the_worker(env: pytest.MonkeyPatch) -> None:
    from synapse.worker.app import get_app

    get_app.cache_clear()
    registered = AUDIT_PURGE_TASK in get_app().tasks
    get_app.cache_clear()
    assert registered
