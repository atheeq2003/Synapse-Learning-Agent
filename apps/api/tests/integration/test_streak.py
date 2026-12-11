"""The practice streak through the real app: the count of consecutive local days with a completed
check or review, the learner's time zone and its midnight edges, the kinds that count, future rows,
and isolation between learners."""

from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import pytest

from synapse.learning.core import streak as streak_core
from tests.integration.conftest import Stack
from tests.integration.isolation import Harness, User, harness_client
from tests.integration.test_identity import Api
from tests.integration.test_map_stream import concept_row
from tests.integration.topic_fakes import unique

pytestmark = pytest.mark.integration


@pytest.fixture
def api(stack: Stack) -> Iterator[Api]:
    yield from harness_client(stack)


@pytest.fixture
def user(api: Api) -> User:
    return Harness(api).user(confirm=True)


@pytest.fixture
def concept(api: Api) -> UUID:
    return concept_row(api, unique("Streak"))


def streak(api: Api, user: User) -> int:
    response = api.client.get("/v1/streak", headers=user.headers())
    assert response.status_code == 200, response.text
    days: int = response.json()["days"]
    return days


def streak_in(api: Api, user: User, zone: str) -> int:
    """The count as the browser of a learner in `zone` asks for it."""
    response = api.client.get("/v1/streak", params={"tz": zone}, headers=user.headers())
    assert response.status_code == 200, response.text
    days: int = response.json()["days"]
    return days


def set_zone(api: Api, user: User, zone: str) -> None:
    response = api.client.patch("/v1/reminders", json={"timezone": zone}, headers=user.headers())
    assert response.status_code == 200, response.text


def record(
    api: Api,
    user: User,
    concept_id: UUID,
    at: datetime,
    kind: str = "check_answer",
    passed: bool = True,
) -> None:
    """An evidence row written as the owner, as the learning rules would have written it."""
    seq = api.owner(
        "SELECT coalesce(max(seq), 0) + 1 FROM evidence_events WHERE user_id = :u", u=user.id
    )[0][0]
    api.owner(
        "INSERT INTO evidence_events (id, user_id, seq, concept_id, kind, passed, difficulty,"
        " idempotency_key, config_version, graph_version, occurred_at, created_at)"
        " VALUES (:id, :u, :seq, :c, :kind, :passed, 'medium', :key, 1, 1, :at, :at)",
        id=uuid4(),
        u=user.id,
        seq=seq,
        c=concept_id,
        kind=kind,
        passed=passed,
        key=f"streak-{uuid4().hex}",
        at=at,
    )


def local_moment(zone: str, days_ago: int, hour: int, minute: int) -> datetime:
    """A past instant at `hour:minute` on the learner's local day `days_ago` days back."""
    tz = ZoneInfo(zone)
    day: date = datetime.now(tz).date() - timedelta(days=days_ago)
    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=tz).astimezone(UTC)


def test_a_new_learner_has_no_streak(api: Api, user: User) -> None:
    assert streak(api, user) == 0


def test_consecutive_days_are_counted_from_yesterday_while_today_has_none(
    api: Api, user: User, concept: UUID
) -> None:
    set_zone(api, user, "UTC")
    for days_ago in (1, 2, 3):
        record(api, user, concept, local_moment("UTC", days_ago, 12, 0))
    assert streak(api, user) == 3


def test_a_day_with_no_answer_resets_the_count(api: Api, user: User, concept: UUID) -> None:
    set_zone(api, user, "UTC")
    record(api, user, concept, local_moment("UTC", 1, 12, 0))
    record(api, user, concept, local_moment("UTC", 4, 12, 0))
    record(api, user, concept, local_moment("UTC", 5, 12, 0))
    assert streak(api, user) == 1


def test_an_answer_today_counts_today(api: Api, user: User, concept: UUID) -> None:
    set_zone(api, user, "UTC")
    record(api, user, concept, datetime.now(UTC) - timedelta(minutes=1))
    record(api, user, concept, local_moment("UTC", 1, 12, 0))
    assert streak(api, user) == 2


def test_the_learners_zone_moves_the_day_at_its_own_midnight(
    api: Api, user: User, concept: UUID
) -> None:
    # 00:10 on the local day one back in Auckland is still the day before in UTC. Counted in
    # the learner's zone it is yesterday, so the two answers below make a run of two days.
    zone = "Pacific/Auckland"
    set_zone(api, user, zone)
    record(api, user, concept, local_moment(zone, 1, 0, 10))
    record(api, user, concept, local_moment(zone, 2, 23, 50))
    assert streak(api, user) == 2


def test_self_reports_and_inferred_passes_do_not_count(api: Api, user: User, concept: UUID) -> None:
    set_zone(api, user, "UTC")
    record(api, user, concept, local_moment("UTC", 1, 12, 0), kind="self_report", passed=False)
    record(api, user, concept, local_moment("UTC", 2, 12, 0), kind="inferred_pass", passed=True)
    assert streak(api, user) == 0


def test_probe_answers_and_reviews_count(api: Api, user: User, concept: UUID) -> None:
    set_zone(api, user, "UTC")
    record(api, user, concept, local_moment("UTC", 1, 12, 0), kind="probe_answer")
    record(api, user, concept, local_moment("UTC", 2, 12, 0), kind="review")
    assert streak(api, user) == 2


def test_an_answer_after_now_does_not_count(api: Api, user: User, concept: UUID) -> None:
    set_zone(api, user, "UTC")
    record(api, user, concept, datetime.now(UTC) + timedelta(days=1))
    assert streak(api, user) == 0


def test_another_learners_answers_do_not_count(api: Api, user: User, concept: UUID) -> None:
    other = Harness(api).user(confirm=True)
    set_zone(api, other, "UTC")
    record(api, other, concept, local_moment("UTC", 1, 12, 0))
    record(api, other, concept, local_moment("UTC", 2, 12, 0))
    assert streak(api, user) == 0
    assert streak(api, other) == 2


def test_the_route_needs_a_session(api: Api) -> None:
    response = api.client.get("/v1/streak")
    assert response.status_code == 401


def test_the_browser_zone_counts_the_days_when_it_is_sent(
    api: Api, user: User, concept: UUID
) -> None:
    # The saved zone is UTC, where these answers fall on days with no practice. The learner's
    # browser is in Auckland, where they fall on two consecutive days.
    zone = "Pacific/Auckland"
    set_zone(api, user, "UTC")
    moments = [local_moment(zone, 1, 0, 10), local_moment(zone, 2, 23, 50)]
    for moment in moments:
        record(api, user, concept, moment)
    # What the saved zone counts, worked out by the pure rule so the check holds at any hour.
    utc_days = {streak_core.local_day(moment, "UTC") for moment in moments}
    expected_utc = streak_core.count(utc_days, streak_core.local_day(datetime.now(UTC), "UTC"))
    assert streak(api, user) == expected_utc
    assert streak_in(api, user, zone) == 2


def test_an_unknown_or_overlong_browser_zone_falls_back_to_the_saved_zone(
    api: Api, user: User, concept: UUID
) -> None:
    set_zone(api, user, "UTC")
    record(api, user, concept, local_moment("UTC", 1, 12, 0))
    assert streak_in(api, user, "Mars/Olympus_Mons") == 1
    assert streak_in(api, user, "Europe") == 1


def test_a_browser_zone_longer_than_a_zone_name_is_refused(api: Api, user: User) -> None:
    response = api.client.get("/v1/streak", params={"tz": "a" * 65}, headers=user.headers())
    assert response.status_code == 422
