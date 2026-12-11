"""Review reminders through the real app and database: the hourly sweep (one email a local day,
at the learner's hour, only when something is due, never twice), the learner's zone, who is
skipped, the one-click unsubscribe, and the settings the learner saves."""

import asyncio
import re
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import unquote

import pytest

from synapse.learning import reminders
from synapse.learning.core import reminders as rules
from synapse.platform.db import Database, SchedDatabase
from synapse.platform.email import EmailMessage, FakeMailer
from tests.integration.conftest import REMINDER_LINK_SECRET, Stack
from tests.integration.isolation import Harness, User, harness_client
from tests.integration.test_identity import Api
from tests.integration.test_review_session import concept

pytestmark = pytest.mark.integration

WEB = "https://app.synapse.test"
SECRET = REMINDER_LINK_SECRET.encode()
# Cards are due a day before this, and the sweep runs at this instant (13:30 UTC). Each test sets
# the zone and the hour it needs.
NOW = datetime(2026, 12, 11, 13, 30, tzinfo=UTC)
LINK = re.compile(r"\?token=(\S+)")


@pytest.fixture
def api(stack: Stack) -> Iterator[Api]:
    yield from harness_client(stack)


class FailingMailer(FakeMailer):
    async def send(self, message: EmailMessage) -> None:
        raise RuntimeError("provider down")


def set_prefs(api: Api, user: User, *, zone: str = "UTC", hour: int = 8) -> None:
    api.owner(
        "UPDATE users SET timezone = :z, reminder_hour = :h WHERE id = :u",
        z=zone,
        h=hour,
        u=user.id,
    )


def add_reviews(
    api: Api, user: User, count: int, *, due: datetime = NOW - timedelta(days=1)
) -> None:
    for _ in range(count):
        concept_id = concept(api)
        api.owner(
            "INSERT INTO knowledge_states (user_id, concept_id, mastery, cleared, applied,"
            " once_learned, config_version, updated_seq, updated_at, stability_days,"
            " fsrs_difficulty,"
            " due_at, last_review, card_started_at)"
            " VALUES (:u, :c, 900000, false, true, true, 1, 1, now(), 5.0, 5.0,"
            " :due, :last, :started)",
            u=user.id,
            c=concept_id,
            due=due,
            last=due - timedelta(days=30),
            started=due - timedelta(days=31),
        )


def reminders_of(api: Api) -> list[EmailMessage]:
    """The reminder emails only: sign-up and sign-in mail in the same fake mailer is not counted."""
    return [message for message in api.mailer.messages if "/review" in message.text]


def mine(api: Api, user: User) -> list[EmailMessage]:
    """The reminder emails addressed to this learner."""
    return [message for message in reminders_of(api) if message.to == user.email]


def sweep_for(
    api: Api, user: User, *, now: datetime = NOW, mailer: FakeMailer | None = None
) -> int:
    """Run the sweep and count the reminder emails it sent to this learner. Other learners in the
    shared test database may be due as well, so only this learner's emails are counted."""
    before = len(mine(api, user))
    sweep(api, now=now, mailer=mailer)
    return len(mine(api, user)) - before


def sends(api: Api, user: User) -> list[Any]:
    return api.owner(
        "SELECT status, due_count FROM reminder_sends WHERE user_id = :u ORDER BY created_at",
        u=user.id,
    )


def sweep(
    api: Api,
    *,
    now: datetime = NOW,
    mailer: FakeMailer | None = None,
    limit: int = reminders.SWEEP_BATCH,
) -> int:
    async def run() -> int:
        sched = SchedDatabase(api.stack.sched_url)
        database = Database(api.stack.app_url)
        try:
            return await reminders.sweep(
                sched_db=sched,
                database=database,
                mailer=mailer or api.mailer,
                web_base_url=WEB,
                secret=SECRET,
                now=now,
                limit=limit,
            )
        finally:
            await sched.dispose()
            await database.dispose()

    return asyncio.run(run())


def token_in(message: EmailMessage) -> str:
    match = LINK.search(message.text)
    assert match is not None
    return unquote(match[1])


def harness(api: Api) -> Harness:
    return Harness(api=api)


def test_one_email_at_the_reminder_hour_names_the_due_count(api: Api) -> None:
    user = harness(api).user(confirm=True)
    set_prefs(api, user)
    add_reviews(api, user, 3)

    assert sweep_for(api, user) == 1

    (message,) = mine(api, user)
    assert message.to == user.email
    assert message.subject == "3 reviews due. About 3 minutes."
    assert f"{WEB}/review" in message.text
    assert sends(api, user) == [("sent", 3)]


def test_learners_past_one_batch_are_still_reminded(api: Api) -> None:
    h = harness(api)
    learners = [h.user(confirm=True) for _ in range(3)]
    for learner in learners:
        set_prefs(api, learner)
        add_reviews(api, learner, 1)

    sweep(api, limit=1)  # one learner per page: the sweep must page through all of them

    assert [len(mine(api, learner)) for learner in learners] == [1, 1, 1]


def test_no_email_when_nothing_is_due(api: Api) -> None:
    user = harness(api).user(confirm=True)
    set_prefs(api, user)
    add_reviews(api, user, 1, due=NOW + timedelta(days=2))

    assert sweep_for(api, user) == 0
    assert mine(api, user) == []
    assert sends(api, user) == []


def test_nothing_is_sent_before_the_reminder_hour(api: Api) -> None:
    user = harness(api).user(confirm=True)
    set_prefs(api, user, zone="Europe/London", hour=14)  # 13:30 UTC is 13:30 in London
    add_reviews(api, user, 1)

    assert sweep_for(api, user) == 0
    assert sweep_for(api, user, now=NOW + timedelta(hours=1)) == 1  # 14:30 in London
    assert len(mine(api, user)) == 1


def test_the_hour_is_the_learners_own_zone(api: Api) -> None:
    user = harness(api).user(confirm=True)
    set_prefs(api, user, zone="Pacific/Auckland", hour=8)  # 02:30 local at NOW
    add_reviews(api, user, 1)

    assert sweep_for(api, user) == 0
    assert sweep_for(api, user, now=NOW + timedelta(hours=6)) == 1  # 08:30 local, the next day
    assert sends(api, user) == [("sent", 1)]


def test_a_retried_or_repeated_sweep_never_sends_twice(api: Api) -> None:
    user = harness(api).user(confirm=True)
    set_prefs(api, user)
    add_reviews(api, user, 2)

    assert sweep_for(api, user) == 1
    assert sweep_for(api, user) == 0  # the same run again
    assert sweep_for(api, user, now=NOW + timedelta(hours=1)) == 0  # the next hour, same local day
    assert len(mine(api, user)) == 1
    assert sends(api, user) == [("sent", 2)]


def test_at_most_one_email_a_day_then_one_the_next_day(api: Api) -> None:
    user = harness(api).user(confirm=True)
    set_prefs(api, user)
    add_reviews(api, user, 1)

    assert sweep_for(api, user) == 1
    assert sweep_for(api, user, now=NOW + timedelta(days=1)) == 1
    assert len(mine(api, user)) == 2


def test_a_failed_send_is_settled_and_not_sent_again(api: Api) -> None:
    user = harness(api).user(confirm=True)
    set_prefs(api, user)
    add_reviews(api, user, 1)

    assert sweep_for(api, user, mailer=FailingMailer()) == 0  # the provider refused
    assert sends(api, user) == [("failed", 1)]
    assert sweep_for(api, user) == 0  # the same day: no second attempt
    assert mine(api, user) == []


def test_a_time_zone_change_cannot_send_a_second_email_that_day(api: Api) -> None:
    user = harness(api).user(confirm=True)
    set_prefs(api, user, zone="UTC", hour=8)
    add_reviews(api, user, 1)
    assert sweep_for(api, user) == 1

    # Auckland is now 08:30 on the 12th: a new local date, but only six hours after the send.
    api.owner("UPDATE users SET timezone = 'Pacific/Auckland' WHERE id = :u", u=user.id)
    assert sweep_for(api, user, now=NOW + timedelta(hours=6)) == 0
    # Back to UTC, same local date: the one row for the 11th stays the only one.
    api.owner("UPDATE users SET timezone = 'UTC' WHERE id = :u", u=user.id)
    assert sweep_for(api, user, now=NOW + timedelta(hours=7)) == 0
    assert len(mine(api, user)) == 1
    assert len(sends(api, user)) == 1


def test_the_skips_are_unconfirmed_demo_deleting_and_reminders_off(api: Api) -> None:
    h = harness(api)
    skipped_unconfirmed = h.user(confirm=False)
    demo = h.user(confirm=True)
    deleting = h.user(confirm=True)
    off = h.user(confirm=True)
    eligible = h.user(confirm=True)
    for learner in (skipped_unconfirmed, demo, deleting, off, eligible):
        set_prefs(api, learner)
        add_reviews(api, learner, 1)
    api.owner("UPDATE users SET is_demo = true WHERE id = :u", u=demo.id)
    api.owner(
        "UPDATE users SET status = 'deleting', deletion_requested_at = now() WHERE id = :u",
        u=deleting.id,
    )
    api.owner("UPDATE users SET reminders_on = false WHERE id = :u", u=off.id)

    assert sweep_for(api, eligible) == 1
    (message,) = mine(api, eligible)
    assert message.subject == "1 review due. About 1 minute."
    for skipped in (skipped_unconfirmed, demo, deleting, off):
        assert mine(api, skipped) == []
        assert sends(api, skipped) == []


def test_the_unsubscribe_link_turns_reminders_off_without_sign_in(api: Api) -> None:
    user = harness(api).user(confirm=True)
    set_prefs(api, user)
    add_reviews(api, user, 1)
    assert sweep_for(api, user) == 1
    token = token_in(mine(api, user)[-1])
    assert rules.read_unsubscribe_token(SECRET, token) == user.id

    api.client.cookies.clear()  # no session, no CSRF: the link alone is the proof
    response = api.client.post("/v1/reminders/unsubscribe", json={"token": token})
    assert response.status_code == 204, response.text

    settings = api.client.get("/v1/reminders", headers=user.headers()).json()
    assert settings["enabled"] is False
    assert sweep_for(api, user, now=NOW + timedelta(days=1)) == 0


@pytest.mark.parametrize(
    "tamper", [lambda t: t[:-1] + ("0" if t[-1] != "0" else "1"), lambda _: "x"]
)
def test_a_tampered_or_made_up_token_is_refused(api: Api, tamper: Any) -> None:
    user = harness(api).user(confirm=True)
    token = rules.unsubscribe_token(SECRET, user.id)
    response = api.client.post("/v1/reminders/unsubscribe", json={"token": tamper(token)})
    assert response.status_code == 400
    assert response.json()["code"] == "reminder_link_invalid"


def test_settings_default_then_save(api: Api) -> None:
    user = harness(api).user(confirm=True)
    headers = user.headers()
    assert api.client.get("/v1/reminders", headers=headers).json() == {
        "enabled": True,
        "hour": 8,
        "timezone": "UTC",
    }

    saved = api.client.patch(
        "/v1/reminders",
        json={"hour": 18, "timezone": "Europe/London"},
        headers=headers,
    )
    assert saved.status_code == 200, saved.text
    assert saved.json() == {"enabled": True, "hour": 18, "timezone": "Europe/London"}

    off = api.client.patch("/v1/reminders", json={"enabled": False}, headers=headers)
    assert off.json() == {"enabled": False, "hour": 18, "timezone": "Europe/London"}
    assert api.client.get("/v1/reminders", headers=headers).json()["enabled"] is False


@pytest.mark.parametrize(
    ("body", "status", "code"),
    [
        ({"timezone": "Mars/Olympus_Mons"}, 422, "reminder_settings_invalid"),
        ({"hour": 24}, 422, "validation_failed"),
        ({"hour": -1}, 422, "validation_failed"),
        ({}, 422, "validation_failed"),
    ],
)
def test_a_bad_setting_is_refused_and_nothing_changes(
    api: Api, body: dict[str, Any], status: int, code: str
) -> None:
    user = harness(api).user(confirm=True)
    response = api.client.patch("/v1/reminders", json=body, headers=user.headers())
    assert response.status_code == status
    assert response.json()["code"] == code
    assert api.client.get("/v1/reminders", headers=user.headers()).json()["hour"] == 8


def test_a_saved_zone_is_read_back_by_the_sweep(api: Api) -> None:
    user = harness(api).user(confirm=True)
    api.client.patch(
        "/v1/reminders", json={"timezone": "America/New_York", "hour": 9}, headers=user.headers()
    )
    add_reviews(api, user, 1)
    # 13:30 UTC is 08:30 in New York: not yet 09:00.
    assert sweep_for(api, user) == 0
    assert sweep_for(api, user, now=NOW + timedelta(minutes=30)) == 1
